import json,sys
sys.path.insert(0,"."); from scripts import ops_suite as S
ids=[j["id"] for j in S.JOBS]
want=json.load(open(".github/scratch/models.json")); out=[]
for tree,ref in (("p2","e589d7b74694a8808d69fe60e7ac7f3e45de801d"),("p1","fe88030dcec764ff0d53dbee5edb2ddcd80d80c6")):
  for m in want:
     n=m["shards"]; use=[i for i in ids if not m.get("jobs") or i in m["jobs"]]
     for s in range(n):
         part=use[s::n]
         if part: out.append({"tree":tree,"ref":ref,"name":m["name"],"image":m["image"],"shard":s,"jobs":" ".join("--job "+i for i in part)})
print("matrix="+json.dumps({"include":out}))
