# SPDX-License-Identifier: AGPL-3.0-or-later
import json,urllib.request,sys,subprocess
def get(u,h={}): return urllib.request.urlopen(urllib.request.Request(u,headers=h),timeout=60).read()
repo,tag=sys.argv[1].split(":")
t=json.loads(get(f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"))["token"]
m=json.loads(get(f"https://registry-1.docker.io/v2/{repo}/manifests/{tag}",{"Authorization":"Bearer "+t,"Accept":"application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json"}))
l=next(l for l in m["layers"] if ("gguf" in l["mediaType"] and "mmproj" not in l["mediaType"]) or "weight.v1.raw" in l["mediaType"])
subprocess.run(["curl","-sSL","--retry","3","-o",sys.argv[2],"-H","Authorization: Bearer "+t,f"https://registry-1.docker.io/v2/{repo}/blobs/{l['digest']}"],check=True)
