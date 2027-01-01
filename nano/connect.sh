# Victorious <Victorious93@users.noreply.github.com>
# Run with sh on Linux or in VictorSuite.
set -eu
if [ "$#" -ne 2 ]; then echo "Usage: sh connect.sh USER HOST" >&2; exit 2; fi
case "$1" in ''|-*|*[!a-zA-Z0-9_-]*) exit 2;; esac
case "$2" in ''|-*|*[!a-zA-Z0-9._-]*) exit 2;; esac
cd "$HOME/.ssh"
exec ssh -F /dev/null -tt -o StrictHostKeyChecking=yes \
    -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile=./nano_hosts \
    -o HostKeyAlias=victor-nano -o HostKeyAlgorithms=ssh-ed25519 \
    -o UpdateHostKeys=no -o IdentitiesOnly=yes -i ./nano_key \
    -o PreferredAuthentications=publickey -o ConnectTimeout=6 \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=2 \
    -l "$1" "$2" 'exec tmux new-session -A -s victor'
