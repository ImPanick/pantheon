# SPDX-License-Identifier: AGPL-3.0-or-later
import json,sys
sys.path.insert(0,"."); from scripts import ops_suite as S
ids=[j["id"] for j in S.JOBS]
want=json.load(open(".github/scratch/models.json")); out=[]
for m in want:
    n=m["shards"]; use=[i for i in ids if not m.get("jobs") or i in m["jobs"]]
    for s in range(n):
        part=use[s::n]
        if part: out.append({"name":m["name"],"image":m["image"],"shard":s,"jobs":" ".join("--job "+i for i in part)})
print("matrix="+json.dumps({"include":out}))
