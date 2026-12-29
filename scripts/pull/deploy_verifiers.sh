#!/bin/bash
# Mac only. Put payment_history.py and the verifiers that keep payment rows (R28) into the VM
# checkouts that run the county checkers: VM1 ~/foreclosure-scraper-db, VM3 ~/foreclosure-scraper.
# The pull's own copy (~/pull/code, deployed by git archive) is never touched here.
#
#   deploy_verifiers.sh vm1|vm3            DRY RUN: overlay a staging copy under /tmp and import it
#   deploy_verifiers.sh vm1|vm3 --apply    same test, back up, then copy into the checkout
#   deploy_verifiers.sh vm1|vm3 --undo <stamp>
#
# Files come from the committed HEAD. ~/.config/pull_hosts.env supplies VM1=user@host, VM3=user@host.
set -eu
cd "$(dirname "$0")/../.."
. "$HOME/.config/pull_hosts.env"
K=$HOME/.ssh/oracle_vm_correct
case ${1:-} in
  vm1) H=${VM1:?VM1 not set}; DIR=foreclosure-scraper-db ;;
  vm3) H=${VM3:?VM3 not set}; DIR=foreclosure-scraper ;;
  *) sed -n '2,12p' "$0"; exit 2 ;;
esac
MODE=${2:-}
P=src/foreclosure_scraper
V=$P/verification/verifiers
FILES="$P/payment_history.py $V/_sc_bills.py"
for n in alamance billtrax buncombe devnet florence greenville itspublic munis paystar paystar_search ptscloud qpaybill; do
  FILES="$FILES $V/tax_lien_$n.py"
done
run() { ssh -i "$K" -o BatchMode=yes "$H" "$@"; }

if [ "$MODE" = --undo ]; then
  run "cd $DIR && b=\$HOME/bak_verifiers/${3:?stamp} && tar xzf \$b.tgz && while read -r f; do rm -f \"\$f\"; done < \$b.new && echo restored"
  exit 0
fi

MODS=""
for f in $FILES; do m=${f#src/}; m=${m%.py}; MODS="$MODS ${m//\//.}"; done
IMPORT="import importlib,sys
for m in sys.argv[1:]: importlib.import_module(m)
import foreclosure_scraper as p; print('import ok', len(sys.argv)-1, 'modules from', p.__path__[0])"
PY="\$HOME/$DIR/.venv/bin/python3.12"

run "rm -rf /tmp/verifier_stage && mkdir -p /tmp/verifier_stage && cp -a $DIR/src /tmp/verifier_stage/"
git archive HEAD $FILES | run "tar x -C /tmp/verifier_stage"
echo "$IMPORT" | run "cd /tmp/verifier_stage && PYTHONPATH=/tmp/verifier_stage/src $PY - $MODS"
run "for f in $(echo $FILES); do if [ ! -f $DIR/\$f ]; then echo \"new      \$f\"; elif cmp -s $DIR/\$f /tmp/verifier_stage/\$f; then echo \"same     \$f\"; else echo \"replaces \$f\"; fi; done"

if [ "$MODE" != --apply ]; then
  echo "DRY RUN: the checkout was not changed"
  exit 0
fi
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
run "cd $DIR && mkdir -p \$HOME/bak_verifiers && : > \$HOME/bak_verifiers/$STAMP.new && old= && for f in $(echo $FILES); do if [ -f \$f ]; then old=\"\$old \$f\"; else echo \$f >> \$HOME/bak_verifiers/$STAMP.new; fi; done && tar czf \$HOME/bak_verifiers/$STAMP.tgz \$old"
git archive HEAD $FILES | run "tar x -C $DIR"
if ! echo "$IMPORT" | run "cd $DIR && PYTHONPATH=\$HOME/$DIR/src $PY - $MODS"; then
  echo "import failed in the checkout: putting the old files back"
  "$0" "$1" --undo "$STAMP"
  exit 1
fi
echo "APPLIED. undo: scripts/pull/deploy_verifiers.sh $1 --undo $STAMP"
