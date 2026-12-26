# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether one command a person is asked to approve can be taken back.

The approval gate asks a different question of the same text: does this destroy
something Pantheon knows about (`src/shell_reading.py`). A command it had no
entry for was not on that list, and a card said "reversible" of it, which is a
promise. Here the promise is made only for what is known to keep it: a command
that only looks, or one with a plain opposite (start and stop, attach and
detach, take a snapshot). Anything else, a script and a program nobody listed
included, is one a person should read as if it can't be undone.

Each command the reader reaches is asked, inside `sudo`, `sh -c`, a loop or
`$(…)`, and the answer for the whole is the worst of them.
"""
from __future__ import annotations

import os
import re
from typing import Callable, Dict, FrozenSet, List, Union


def _set(words: str) -> FrozenSet[str]:
    return frozenset(words.split())


#: What these do is print, whatever they are handed. A file they are told to
#: write over is the reader's to see (`writes_of`), not theirs.
LOOKS = _set(
    "cat tac ls ll dir grep egrep fgrep zgrep zcat head tail less more ss netstat ping ping6 stat test [ [[ dig host "
    "nslookup getent uptime df du free ps pgrep pidof top htop id who w whoami last lastlog uname arch env printenv echo "
    "printf true false : sleep wait wc sort cut tr xargs lsblk blkid lscpu lsmod lspci lsusb "
    "lshw lsof lsns lsattr findmnt md5sum sha1sum sha256sum sha512sum b2sum cksum cmp comm diff file which whereis type "
    "readlink realpath basename dirname column jq od strings nproc vmstat iostat mpstat sar pidstat traceroute "
    "tracepath mtr whois journalctl sensors base64 seq date expr read cd pushd popd pwd export set unset local "
    "exit return break continue shift trap ulimit umask timeout pveversion pveperf corosync-quorumtool pg_isready "
    "pvs vgs lvs pvdisplay vgdisplay lvdisplay pvscan vgscan lvscan arp getfacl namei cal nl fold rev "
    "getenforce nmap get-service get-process get-eventlog get-winevent get-childitem get-content get-item get-date get-netipaddress "
    "get-netadapter get-volume get-disk get-psdrive get-hotfix get-computerinfo get-scheduledtask get-smbshare "
    "test-path test-netconnection test-connection resolve-dnsname select-object where-object sort-object format-table "
    "format-list measure-object out-string write-output write-host select-string "
)
#: Wrappers: what they run is asked for itself.
_CARRIES = _set("sudo doas nice ionice stdbuf flock nohup time setsid command builtin exec runuser systemd-run env "
                "timeout xargs watch taskset chrt sh bash zsh dash ash ksh busybox ssh su eval strace unbuffer")
#: Each of these is undone by another in the same line, or changes nothing.
OPPOSITES: Dict[str, FrozenSet[str]] = {
    "systemctl": _set("start stop restart try-restart reload reload-or-restart enable disable reenable mask unmask "
                      "daemon-reload reset-failed reboot status show cat is-active is-enabled is-failed "
                      "is-system-running list-jobs list-units list-unit-files list-timers list-sockets list-dependencies"),
    "service": _set("start stop restart reload status force-reload"),
    "docker": _set("context:ls context:show start stop restart pause unpause run create pull ps logs inspect images top stats port diff version "
                   "info events search history exec wait rename attach "
                   "network:create network:connect network:disconnect network:ls network:inspect volume:create "
                   "volume:ls volume:inspect container:start container:stop container:restart container:ls "
                   "container:inspect container:logs container:pause container:unpause image:ls image:inspect image:pull "
                   "system:df system:info compose:up compose:start compose:stop compose:restart compose:ps compose:logs "
                   "compose:config compose:pull compose:images compose:top compose:pause compose:unpause compose:down "
                   "compose:create compose:build service:ls service:ps service:logs service:inspect node:ls stack:ls"),
    "qm": _set("start stop shutdown reboot reset suspend resume snapshot listsnapshot list status config showcmd pending "
               "clone create guest:cmd guest:exec-status wait migrate resize"),
    "pct": _set("start stop shutdown reboot suspend resume snapshot listsnapshot list status config pending clone create "
                "exec cpusets df fsck mount unmount migrate"),
    "pvesm": _set("status list add path scan alloc apiinfo extractconfig"),
    "pvecm": _set("status nodes expected"),
    "pvesh": _set("get ls usage"),
    "ha-manager": _set("status config add groupconfig"),
    "zfs": _set("list get snapshot snap bookmark hold holds release mount unmount create clone userspace diff version"),
    "zpool": _set("status list get iostat history events scrub import export online offline version"),
    "virsh": _set("list start shutdown reboot suspend resume dominfo domstate dumpxml autostart snapshot-create-as "
                  "snapshot-create snapshot-list net-list net-info net-start pool-list pool-info vol-list nodeinfo "
                  "domifaddr domblklist"),
    "lxc": _set("start stop restart pause list info config:show snapshot launch exec"),
    "incus": _set("start stop restart pause list info config:show snapshot:create launch exec"),
    "kubectl": _set("get describe logs top explain version cluster-info api-resources scale cordon uncordon drain exec "
                    "rollout:status rollout:restart rollout:undo rollout:history rollout:pause rollout:resume auth:can-i "
                    "port-forward diff wait label annotate taint config:view config:get-contexts events"),
    "helm": _set("list ls status history get show search repo:list repo:update template version lint"),
    "ip": _set("a addr address l link r ro route rule n neigh neighbor netns -br"),
    "ufw": _set("status allow deny reject limit enable disable reload app route logging delete insert version"),
    "apt": _set("update upgrade install list show search policy download depends rdepends"),
    "apt-get": _set("update upgrade install download check"),
    "apt-cache": frozenset({"*"}),
    "apt-mark": frozenset({"*"}),
    "dnf": _set("install list info search repolist check-update makecache provides history"),
    "yum": _set("install list info search repolist check-update makecache provides history"),
    "zypper": _set("install in refresh ref list-updates lu info search se repos lr"),
    "apk": _set("add update info list search policy"),
    "pip": _set("install list show freeze check download"),
    "pip3": _set("install list show freeze check download"),
    "npm": _set("install ls list view outdated audit"),
    "snap": _set("install list info start stop restart find enable disable"),
    "chronyc": _set("tracking sources sourcestats activity ntpdata"), "bridge": _set("link fdb vlan mdb"),
    "pveam": _set("list available update download"), "iscsiadm": _set("-m"), "certbot": _set("certificates"),
    "git": _set("status log diff show fetch clone branch tag remote add commit rev-parse ls-files describe blame"),
    "crontab": _set("-l"),
    "nginx": _set("-t -T -v -V reload reopen"),
    "apachectl": _set("configtest graceful start stop restart status -t -S"),
    "apache2ctl": _set("configtest graceful start stop restart status -t -S"),
    "haproxy": _set("-c -v -vv"),
    "caddy": _set("validate reload version list-modules adapt"),
    "named-checkconf": frozenset({"*"}), "named-checkzone": frozenset({"*"}),
    "sshd": _set("-t -T"), "visudo": _set("-c"), "postfix": _set("status check start stop reload"),
    "rndc": _set("status reload"), "unbound-control": _set("status reload stats_noreset list_local_zones"),
    "dpkg": _set("-l -L -s -S --list --status --listfiles --configure --print-architecture"), "dpkg-query": frozenset({"*"}),
    "rpm": _set("-q -qa -qi -ql -qf -V"),
    "timedatectl": _set("status show list-timezones timesync-status"),
    "hostnamectl": _set("status"), "loginctl": _set("list-sessions list-users show-session session-status user-status"),
    "resolvectl": _set("status query statistics flush-caches"),
    "tailscale": _set("status ip ping netcheck up down version whois"),
    "wg": _set("show showconf"), "wg-quick": _set("up down"),
    "nmcli": _set("general device:status device:show connection:show connection:up connection:down con:show con:up "
                  "con:down c:show c:up c:down dev:status dev:show d:show radio"),
    "networkctl": _set("status list up down reload renew lldp"),
    "netplan": _set("get try status generate"),
    "nft": _set("list"),
    "mount": frozenset({"*"}), "umount": frozenset({"*"}), "swapon": frozenset({"*"}), "swapoff": frozenset({"*"}),
    "modprobe": frozenset({"*"}), "rmmod": frozenset({"*"}), "insmod": frozenset({"*"}),
    "mkdir": frozenset({"*"}), "touch": frozenset({"*"}), "ln": frozenset({"*"}), "cp": frozenset({"*"}),
    "tee": frozenset({"*"}), "rsync": frozenset({"*"}), "install": frozenset({"*"}), "scp": frozenset({"*"}),
    "tar": frozenset({"*"}), "gzip": _set("-l -t -k -c"), "reboot": frozenset({"*"}),
    "useradd": frozenset({"*"}), "groupadd": frozenset({"*"}), "adduser": frozenset({"*"}), "addgroup": frozenset({"*"}),
    "redis-cli": _set("ping info get keys scan ttl llen dbsize client:list config:get memory slowlog"),
    "mdadm": _set("--detail -D --examine -E --query -Q"),
    "nvme": _set("list smart-log id-ctrl id-ns error-log list-subsys"),
    "ceph": _set("status -s health df version versions osd:tree osd:df osd:status osd:stat mon:stat pg:stat osd:set osd:unset osd:out osd:in"),
    "rbd": _set("ls list info status du showmapped map unmap"),
    "btrfs": _set("subvolume:list subvolume:show subvolume:snapshot filesystem:show filesystem:df filesystem:usage "
                  "scrub:start scrub:status scrub:cancel device:stats"),
    "cryptsetup": _set("status luksdump isluks open luksopen close luksclose"),
    "restic": _set("snapshots ls stats check find diff backup version"),
    "borg": _set("list info check create diff"),
    "terraform": _set("plan show validate output version providers graph"),
    "tofu": _set("plan show validate output version providers graph"),
    "openssl": _set("x509 verify s_client version ciphers crl req"),
    "restart-service": frozenset({"*"}), "start-service": frozenset({"*"}), "stop-service": frozenset({"*"}),
    "suspend-service": frozenset({"*"}), "resume-service": frozenset({"*"}), "clear-dnsclientcache": frozenset({"*"}),
    "register-dnsclient": frozenset({"*"}), "restart-computer": frozenset({"*"}), "enable-netadapter": frozenset({"*"}),
    "disable-netadapter": frozenset({"*"}), "restart-netadapter": frozenset({"*"}),
}
OPPOSITES.update({"podman": OPPOSITES["docker"], "nerdctl": OPPOSITES["docker"],
                  "docker-compose": _set("up start stop restart ps logs config pull images top pause unpause down create build")})
#: Options that take the word after them, so it isn't the subcommand.
_TAKES = {
    "kubectl": _set("-n --namespace --context --kubeconfig --cluster --user"),
    "helm": _set("-n --namespace --kube-context --kubeconfig"),
    "docker": _set("-H --host --context -c --config -f --file -p --project-name --project-directory --env-file --profile"),
    "docker-compose": _set("-f --file -p --project-name --project-directory --env-file --profile"),
    "systemctl": _set("-H --host -M --machine -t --type -p --property"),
    "git": _set("-C -c --git-dir --work-tree"), "ip": _set("-n -netns -f -family"), "apt-get": _set("-o -t"),
    "apt": _set("-o -t"), "redis-cli": _set("-h -p -a -n -u --user --pass"), "tailscale": _set("--socket"),
    "ceph": _set("-c --conf -n --name -k --keyring"), "virsh": _set("-c --connect"), "snap": frozenset(),
}
_TAKES["podman"] = _TAKES["nerdctl"] = _TAKES["docker"]


def _has(args: List[str], *flags: str) -> bool:
    """Whether an option is there, alone, joined (`-rf`) or with `=`."""
    for a in args:
        for f in flags:
            if a == f or (f.startswith("--") and a.startswith(f + "=")) or (
                    len(f) == 2 and re.fullmatch(r"-[A-Za-z]+", a) and f[1] in a[1:]):
                return True
    return False


def _web(args: List[str]) -> bool:
    if _has(args, "-d", "-F", "-T", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "--form",
            "--upload-file", "-K", "--config", "--post-data", "--post-file", "--body-data"):
        return False
    for j, a in enumerate(args):
        if re.fullmatch(r"-[A-Za-z]*X", a) or a in ("--request", "--method"):
            if (args[j + 1:] or ["?"])[0].upper() not in ("GET", "HEAD", "OPTIONS"):
                return False
        m = re.match(r"(?:-X|--request=|--method=)(\S+)", a)
        if m and m.group(1).upper() not in ("GET", "HEAD", "OPTIONS"):
            return False
    return True


def _tables(args: List[str]) -> bool:
    """`iptables`: a rule put in or taken out by itself, or a look. One taken
    out by its number isn't in the command, so the command can't put it back."""
    if any(a in ("-D", "--delete") and args[j + 2:] and args[j + 2].isdigit() for j, a in enumerate(args)):
        return False
    return not _has(args, "-F", "-X", "-Z", "-P", "-R", "-E", "--flush", "--delete-chain", "--policy", "--replace",
                    "--zero", "--rename-chain")


def _shell_reads_input(command: str) -> bool:
    """`bash < x.sh`, `… | sh`: what it runs is not in the words shown."""
    words = command.split()
    return _named(command) in ("sh", "bash", "zsh", "dash", "ash", "ksh") and not any(
        re.fullmatch(r"-[a-z]*c[a-z]*", w) for w in words[1:])


def _said(args: List[str]) -> List[str]:
    return [a for a in args if not a.startswith("-")]


def _awk(args: List[str]) -> bool:
    """A program that runs another, or prints into a file, does more than look."""
    return not re.search(r"system\s*\(|print[^;}]*[>|]|\|&?\s*getline|inplace", " ".join(args))


def _sed(args: List[str]) -> bool:
    if _has(args, "--in-place") or any(re.match(r"-[nEersuz]*i", x) for x in args):
        return False
    return not re.search(r"(?:^|[\s;{}/$\d'\"])[wW]\s+[^\s;}]|/[gIp\d]*e[gIp\d]*(?:$|[\s;}'\"])", " ".join(args))


#: Options that make a listed change one that can't be taken back.
_FOR_GOOD = {
    "kubectl": _set("--force --delete-emptydir-data --delete-local-data --prune"),
    "zpool": _set("-F -FX --rewind-to-checkpoint"),
    "apt": _set("--allow-downgrades --allow-remove-essential --allow-change-held-packages --force-yes --reinstall"),
    "helm": _set("--force"), "tar": _set("--remove-files --recursive-unlink --overwrite"),
    "docker": _set("-v --volumes --rmi --remove-orphans"),
}
_FOR_GOOD["apt-get"] = _FOR_GOOD["apt"]
_FOR_GOOD["git"] = _set("--output")

#: Programs that look or change by their options.
def _one_file(args: List[str]) -> bool:
    return len(_said(args)) < 2


BY_OPTION: Dict[str, Callable[[List[str]], bool]] = {
    # The second name `uniq` and `xxd -r` are given is one they write.
    "uniq": _one_file, "xxd": _one_file,
    "yq": lambda a: not _has(a, "-i", "--inplace"), "tree": lambda a: not _has(a, "-o"),
    "find": lambda a: not any(x.startswith("-fprint") or x == "-fls" for x in a),
    "ufw": lambda a: not ("delete" in a and a[-1].isdigit() and a[-2] in ("delete", "--force")),
    "apt": lambda a: not any(re.fullmatch(r"[a-z0-9][a-z0-9.+:]*(?:-[a-z0-9.+:]+)*-", x) for x in a),
    "redis-cli": lambda a: bool(_plain("redis-cli", a)),        # with none it takes them from its input
    "node": lambda a: a == ["-v"],
    "storcli": lambda a: "show" in a, "storcli64": lambda a: "show" in a, "perccli": lambda a: "show" in a,
    "sed": _sed, "awk": _awk, "gawk": _awk, "mawk": _awk, "nawk": _awk,
    "curl": _web, "wget": _web,
    "iptables": _tables, "ip6tables": _tables, "ebtables": _tables,
    "hostname": lambda a: not _said(a), "dmesg": lambda a: not _has(a, "-C", "-c", "-D", "--clear", "--read-clear"),
    "sysctl": lambda a: not _has(a, "-w", "-p", "--write", "--load", "--system") and not any("=" in x for x in a),
    "smartctl": lambda a: not _has(a, "-s", "-o", "-S", "--smart", "--offlineauto", "--saveauto", "--set"),
    "ethtool": lambda a: not any(re.match(r"-(-set|[sAKGCLpEfX])", x) for x in a),
    "ipmitool": lambda a: bool({"status", "list", "elist", "info", "print", "sensor", "get"} & set(a)) and "clear" not in a,
    "route": lambda a: not ({"flush"} & set(a)),
    "tcpdump": lambda a: not _has(a, "-w"),
    "psql": lambda a: _has(a, "-l", "--list"),
    # A disk only grows, and to a size of its own it may be cut.
    "qm": lambda a: "resize" not in a or any(x.startswith("+") for x in a),
    "vzdump": lambda a: not _has(a, "--remove", "--prune-backups", "--maxfiles"),
    "firewall-cmd": lambda a: not any(x.startswith(("--delete", "--load-", "--reset-to-defaults")) for x in a),
}
BY_OPTION["apt-get"] = BY_OPTION["apt"]


def _plain(program: str, args: List[str]) -> List[str]:
    takes, out, skip = _TAKES.get(program, frozenset()), [], False
    for a in args:
        if skip:
            skip = False
        elif a in takes:
            skip = True
        elif not a.startswith("-"):
            out.append(a.lower())
    return out


def _one(command: str) -> bool:
    words = command.split()
    while words and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words.pop(0)
    if not words:
        return True
    program, args = os.path.basename(words[0].replace("\\", "/")).lower().removesuffix(".exe"), words[1:]
    if program in _CARRIES:
        return True
    if program in LOOKS:
        return not (program == "date" and _has(args, "-s", "--set"))
    if args and all(a in ("--version", "--help", "-h", "-V", "version") for a in args):
        return True
    if program in BY_OPTION and not BY_OPTION[program](args):
        return False
    known: Union[FrozenSet[str], None] = OPPOSITES.get(program)
    if known is None:
        return program in BY_OPTION
    if program in ("docker", "podman", "nerdctl") and "run" in args:
        # Left running from an image as it comes, it is a service that can be
        # stopped. Run now, or told what to run on the host's files or with its
        # powers, it is a program that does what it does.
        from src.shell_reading import _run_options, _Word
        options, rest = _run_options([_Word(text=a) for a in args[args.index("run") + 1:]])
        said = [w.text for w in options]
        reaches = any(re.match(r"-v|--(volume|mount|volumes-from|device|privileged|cap-add|pid)\b", a) for a in said)
        if (not (_has(said, "-d", "--detach")) or "--rm" in said or (reaches and len(rest) > 1)
                or any(re.match(r"(-v|--volume=)?/:|--privileged\b", a) or "src=/," in a or "source=/," in a for a in said)):
            return False
    elif any(not a.endswith("=false") and a.split("=")[0] in _FOR_GOOD.get("docker" if program in ("docker", "podman", "nerdctl", "docker-compose") else program, ())
             for a in args):
        return False
    if "*" in known:
        return True
    said = _plain(program, args)
    if not said:
        return not args or any(a in known for a in args)
    if program == "ip":
        if said[:2] == ["netns", "exec"]:
            return len(args) > args.index("exec") + 2 and _one(" ".join(args[args.index("exec") + 2:]))
        # An address or a route taken out is written in the command; a device's
        # own settings, or what was in a namespace, are not.
        gone = {"flush", "replace", "change"} | ({"del", "delete"} if said[0] in ("l", "link", "netns") else set())
        return said[0] in known and not gone & set(said)
    two = ":".join(said[:2])
    if any(k.startswith(said[0] + ":") for k in known):
        return two in known or (len(said) == 1 and said[0] in known)
    return said[0] in known or any(a in known for a in args if a.startswith("-"))


def _named(command: str) -> str:
    words = [w for w in command.split() if not re.match(r"[A-Za-z_][A-Za-z0-9_]*=", w)] or [":"]
    return os.path.basename(words[0].replace("\\", "/")).lower().removesuffix(".exe")


def is_known(command: str) -> bool:
    """Whether every program `command` runs is one listed here, whatever it is
    told to do: what a way back written beside it can be weighed against. A
    script, or a program nobody listed, is not."""
    from src.shell_reading import commands_run
    runs, unread = commands_run(str(command or ""))
    return not unread and all(not _carried(r) and any(_named(r) in t for t in (LOOKS, _CARRIES, OPPOSITES, BY_OPTION))
                              for r in runs)


def _carried(command: str) -> bool:
    """Whether a shell is handed a script by name: what that does is not in
    the words a person is shown."""
    words = command.split()
    if not words or os.path.basename(words[0]) not in _set("sh bash zsh dash ash ksh su"):
        return False
    rest = [w for w in words[1:] if not w.startswith("-")]
    return bool(rest) and not any("c" in w for w in words[1:] if re.fullmatch(r"-[a-z]+", w))


def can_be_undone(command: str) -> bool:
    """Whether every part of `command` is known to look, or to have a plain
    opposite. False for anything not known, and for what can't be read."""
    from src.shell_reading import DESTROYS, UNREADABLE, WRITES, commands_run, read_shell
    text = str(command or "")
    findings = read_shell(text)
    if any(f.kind in (DESTROYS, UNREADABLE) for f in findings):
        return False
    for f in findings:
        if f.kind == WRITES and not f.path.startswith("/dev/"):
            # A copy beside its original (`x` to `x.bak`) is how a careful
            # change starts; any other file it writes over is gone.
            if not (len(f.sources) == 1 and f.sources[0][0] and f.path.startswith(f.sources[0][0])
                    and re.fullmatch(r"[.~_-][\w.~:+-]*", f.path[len(f.sources[0][0]):])):
                return False
    runs, unread = commands_run(text)
    return not unread and all(_one(r) and not _carried(r) and not _shell_reads_input(r) for r in runs)
