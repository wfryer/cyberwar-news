#!/usr/bin/env bash
# Set up a server timer that asks GitHub to refresh the cybersecurity news feed
# every 15 minutes. Run it as your normal user, not with sudo:
#
#   bash setup-timer.sh
#
# It asks for a GitHub token, tests it, and adds the timer only if the test works.
# The token stays in a private file on this server. It is never put in GitHub.
# Running it again replaces the token and keeps a single timer.
#
# To remove the timer later:  bash setup-timer.sh remove
set -euo pipefail

REPO="wfryer/cyberwar-news"
WORKFLOW="update-feed.yml"
DIR="$HOME/cyberwar-feed"
MARK="# cyberwar-news feed timer"

say() { printf '%s\n' "$*"; }

current_cron() { crontab -l 2>/dev/null || true; }

if [ "$(id -u)" -eq 0 ]; then
  say "Please run this without sudo."; exit 1
fi

if [ "${1:-}" = "remove" ]; then
  current_cron | { grep -vF "$MARK" || true; } | crontab -
  rm -f "$DIR/token"
  say "The timer and its token file are removed. Your other timers were not changed."
  exit 0
fi

umask 077
mkdir -p "$DIR"
chmod 700 "$DIR"

say "Paste your GitHub token, then press Return. Nothing will show on the screen."
read -rs TOKEN
say ""
TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]')"
case "$TOKEN" in
  github_pat_*|ghp_*) ;;
  *) say "That does not look like a GitHub token. Nothing was changed."; exit 1 ;;
esac

cat > "$DIR/refresh.sh" <<SCRIPT
#!/usr/bin/env bash
# Ask GitHub to run the feed update once. Made by setup-timer.sh.
set -uo pipefail
TOKEN_FILE="\${1:-$DIR/token}"
LOG="$DIR/refresh.log"
# The token is passed on standard input so it never shows in the process list.
CODE="\$(printf 'header = "Authorization: Bearer %s"\n' "\$(cat "\$TOKEN_FILE")" | \\
  curl -sS -o /dev/null -w '%{http_code}' --max-time 30 -K - \\
  -X POST -H 'Accept: application/vnd.github+json' \\
  -d '{"ref":"main"}' \\
  'https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW/dispatches' 2>/dev/null)"
printf '%s %s\n' "\$(date '+%Y-%m-%d %H:%M')" "\$CODE" >> "\$LOG"
tail -n 500 "\$LOG" > "\$LOG.tmp" && mv "\$LOG.tmp" "\$LOG"
case "\$CODE" in 2??) exit 0 ;; *) echo "GitHub answered \$CODE"; exit 1 ;; esac
SCRIPT
chmod 700 "$DIR/refresh.sh"

# Test the new token before replacing one that may already work.
printf '%s' "$TOKEN" > "$DIR/token.new"
chmod 600 "$DIR/token.new"
unset TOKEN
say "Testing the token with GitHub..."
if ! RESULT="$("$DIR/refresh.sh" "$DIR/token.new")"; then
  rm -f "$DIR/token.new"
  say "The test did not work. $RESULT"
  say "401 means the token was not copied correctly. 403 or 404 means it needs"
  say "access to $REPO with Actions set to Read and write."
  say "No timer was added."
  exit 1
fi
mv "$DIR/token.new" "$DIR/token"

current_cron > "$DIR/crontab-backup-$(date +%Y%m%d-%H%M%S).txt"
{ current_cron | { grep -vF "$MARK" || true; }
  echo "*/15 * * * * $DIR/refresh.sh >/dev/null 2>&1 $MARK"; } | crontab -

say "SUCCESS: the feed will refresh every 15 minutes."
say "Your timer:"
crontab -l | grep -F "$MARK"
