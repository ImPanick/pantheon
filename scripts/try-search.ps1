# SPDX-License-Identifier: AGPL-3.0-or-later
#Requires -Version 5.1
<#
  Try web search as a branch has it, for real, without touching a running Pantheon.
  From the Pantheon folder, with Docker running:

    git fetch origin <branch>; git show FETCH_HEAD:scripts/try-search.ps1 | Out-String | Invoke-Expression

  It starts a SearXNG of its own at the version that branch ships, runs
  scripts/try_search.py beside it in a container made from the Pantheon image
  already on this machine, prints what each engine said, and removes both. No
  port is opened, and this folder, its .env and its data are not read or changed.
  The searches go to Google and DuckDuckGo from this machine's address.
#>
& {
    $ErrorActionPreference = "Continue"
    $id = "pantheon-try-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
    $tmp = Join-Path ([IO.Path]::GetTempPath()) $id
    try {
        # The Pantheon that is running here, or else the newest image of it.
        $image = docker ps --filter "label=com.docker.compose.service=pantheon" --format "{{.Image}}" | Select-Object -First 1
        if (-not $image) { $image = docker image ls "ghcr.io/impanick/pantheon" --format "{{.ID}}" | Select-Object -First 1 }
        if (-not $image) { Write-Host "Docker isn't running, or this machine has no Pantheon image. Start Docker, and Pantheon once, then try again."; return }
        $commit = git rev-parse --verify --quiet FETCH_HEAD
        $line = git show "${commit}:docker-compose.yml" | Select-String "image: (docker\.io/searxng/searxng:\S+)" | Select-Object -First 1
        if (-not $line) { Write-Host "Run this from the Pantheon folder, right after the git fetch."; return }
        $searxng = $line.Matches[0].Groups[1].Value

        New-Item -ItemType Directory -Path $tmp | Out-Null
        git -c core.autocrlf=false archive --format=zip -o "$tmp/code.zip" $commit core services src config scripts/try_search.py
        Expand-Archive -Path "$tmp/code.zip" -DestinationPath "$tmp/code"

        Write-Host "Starting a SearXNG for this test (the first time downloads about 100 MB) ..."
        # 0.0.0.0 inside the container only: the image listens on IPv6, which a
        # Docker without it has no address for (`B2755`).
        docker create --name "$id-searxng" -e GRANIAN_HOST=0.0.0.0 -e "SEARXNG_SECRET=$([guid]::NewGuid().ToString('N'))" $searxng | Out-Null
        if ($LASTEXITCODE) { return }
        docker cp "$tmp/code/config/searxng/settings.yml" "${id}-searxng:/etc/searxng/settings.yml" | Out-Null
        docker start "$id-searxng" | Out-Null
        docker create --name $id --network "container:$id-searxng" -w /try -e "SEARXNG_INSTANCE=http://127.0.0.1:8080" --entrypoint python $image scripts/try_search.py | Out-Null
        if ($LASTEXITCODE) { return }
        docker cp "$tmp/code/." "${id}:/try" | Out-Null
        docker start -a $id
        if ((docker inspect -f "{{.State.Running}}" "$id-searxng") -ne "true") {
            Write-Host "SearXNG stopped. Its last words:"
            docker logs --tail 5 "$id-searxng"
        }
    }
    finally {
        docker rm -f -v $id "$id-searxng" 2>&1 | Out-Null
        if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    }
}
