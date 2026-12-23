#!/bin/bash
# bump_node.sh <node> <new-version>  — copy latest version dir to the new major
set -e
cd extensions/nodes/$1
old=$(ls -d */ | sed 's|/||' | sort -V | tail -1)
cp -r $old $2
find $2 -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
find $2 -name .pytest_cache -type d -exec rm -rf {} + 2>/dev/null || true
rm -f $2/release.json
python3 - "$2" "$old" <<'PY'
import json,sys,re
new,old=sys.argv[1],sys.argv[2]
p=f'{new}/node-manifest.json'; m=json.load(open(p)); m['version']=new
for k in ('release_notes','released_at','change_kind','breaking'): m.pop(k,None)
json.dump(m,open(p,'w'),indent=2); open(p,'a').write('\n')
PY
echo "$1: $old -> $2"
