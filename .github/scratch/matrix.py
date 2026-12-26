import json,sys
sys.path.insert(0,"."); from scripts import ops_suite as S
ids=[j["id"] for j in S.JOBS]
want=json.load(open(".github/scratch/models.json")); out=[]
for tree,ref in (("p4","4b75ede37ca561d14a1a7d527992ca96f1ab573f"),):
  for m in want:
     n=m["shards"]; use=[i for i in ids if not m.get("jobs") or i in m["jobs"]]
     for s in range(n):
         part=use[s::n]
         if part: out.append({"tree":tree,"ref":ref,"name":m["name"],"image":m["image"],"shard":s,"jobs":" ".join("--job "+i for i in part)})
print("matrix="+json.dumps({"include":out}))
