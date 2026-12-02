"""Exercise the real wrapper with synthetic files and a Docker stub only."""

import hashlib
import os
import secrets
import shutil
import subprocess
import time

import pytest

from conftest import REPO


SERVICES = ("api", "worker", "beat", "signal-rt", "ingest", "postgres", "redis", "nginx")
START = "2026-01-02T03:04:05.987654321Z"
BACK_IMAGE = f"sha256:{999:064x}"
ROLES = ("db_password_aia_api", "db_password_aia_ingest", "db_password_aia_maint")
KEY = "app_master_key"
BACK = "config --images ingest".split()
WEB = "config --images nginx".split()
RESTART = "restart -t 30 api worker beat signal-rt ingest".split()
SWAP = "up -d --no-deps --pull never --no-build --force-recreate nginx".split()

STUB = r"""#!/bin/bash
set -eu
cd "$FIXTURE"
echo "$1" >>calls
case "$1" in
  ps) cut -d '|' -f1 rows ;;
  container)
    [[ "$2" = inspect && "$3" = --format && "$#" = 12 ]] || exit 98
    [[ "$4" = *'.Mounts'* && "$4" = *'.RW'* && "$4" = *'.Source'* ]] || exit 97
    cat rows
    if [ -e drift ]; then mv drift rows; fi
    if [ -n "$LOSE" ]; then rm -f "$LOSE"; fi
    exit "$INSPECT_RC" ;;
  info) exit "$INFO_RC" ;;
  image) [[ "$*" = 'image inspect -f {{.Id}} aia-frontend:aia-local' ]] || exit 96
    cat backup ;;
  compose) printf '%s\n' "$@" >sent; exit "$COMPOSE_RC" ;;
  *) exit 99 ;;
esac
"""


class Fixture:
    def __init__(self, root):
        self.root = root
        self.deploy = root / "fixture" / "deploy"
        self.wd = self.deploy / "compose"
        self.env = self.deploy / "env" / ".env"
        self.scripts = self.deploy / "scripts"
        self.private = root / "private"
        self.bin = root / "bin"
        for d in (self.wd, self.env.parent, self.scripts, self.private, self.bin):
            d.mkdir(parents=True)
        self.base = self.wd / "docker-compose.yml"
        self.dev = self.wd / "docker-compose.dev.yml"
        self.extra = root / "extra.yml"
        for f in (self.base, self.dev, self.extra):
            f.write_text("# synthetic\n")
        self.vars = {
            "HOME": str(root),
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "FIXTURE": str(root),
            "LOSE": "",
            "INFO_RC": "0",
            "INSPECT_RC": "0",
            "COMPOSE_RC": "0",
        }
        for name in ("compose.sh", "app-master-key-ensure.sh"):
            dst = self.scripts / name
            shutil.copyfile(REPO / "deploy/scripts" / name, dst)
            dst.chmod(0o755)
        for p in (
            self.bin / "sudo",
            self.bin / "dockerd",
            self.bin / "chmod",
            self.scripts / "db-role-passwords.sh",
            self.scripts / "start-dockerd.sh",
            self.scripts / "app-master-keygen.sh",
            self.bin / "docker",
        ):
            p.write_text(STUB if p.name == "docker" else '#!/bin/bash\ntouch "$FIXTURE/forbidden"\nexit 99\n')
            p.chmod(0o755)
        self.env.write_text(
            f"COMPOSE_PROJECT_NAME=aia-local\nAIA_VOLUME_PREFIX=original\nAIA_SECRETS_DIR={self.private}\n"
        )
        (self.env.parent / ".env.example").write_text("COMPOSE_PROJECT_NAME=example-name\n")
        self.values = []
        for f in (*ROLES, KEY):
            v = secrets.token_hex(16)
            self.values.append(v)
            (self.private / f).write_text(v)
        self.rows = root / "rows"
        self.roster(False)

    def roster(self, extra, stopped=(), replaced=False):
        lines = []
        for i, service in enumerate(SERVICES):
            layers = f"{self.base},{self.dev}"
            if extra and service in ("api", "ingest"):
                layers += f",{self.extra}"
            fields = f"{self.wd}|{self.env}|{layers}|"
            if service in ("api", "worker"):
                fields += f"bind:false:{self.private / KEY}|"
            if service == "postgres":
                fields += "volume:true:/var/lib/postgresql/data:original_pgdata|"
            if service == "redis":
                fields = "old|old|old|volume:true:/data:original_redisdata|"
            if service == "nginx" and replaced:
                i = 8
            status = "exited" if service in stopped else "running"
            lines.append(f"{i:064x}|sha256:{100 + i:064x}|{START}|{status}|aia-local|{service}|{fields}")
        self.rows.write_text("\n".join(lines) + "\n")

    def run(self, *args, script="compose.sh"):
        r = subprocess.run(
            ["bash", self.scripts / script, *args], capture_output=True, text=True, env=self.vars, timeout=10
        )
        assert not (self.root / "forbidden").exists()
        assert not any(v in r.stdout + r.stderr for v in self.values)
        return r

    def rejected(self, args=WEB):
        assert self.run("--existing-only", *args).returncode != 0
        assert not (self.root / "sent").exists()


@pytest.fixture
def f(tmp_path):
    return Fixture(tmp_path)


@pytest.mark.parametrize("args", [["--get", "COMPOSE_PROJECT_NAME"], ["--resolve"]])
def test_query_never_initializes(f, args):
    f.env.unlink()
    r = f.run(*args)
    assert r.returncode == 0 and "example-name" in r.stdout
    assert not f.env.exists() and not (f.root / "calls").exists()


@pytest.mark.parametrize("args", [WEB, BACK, SWAP, RESTART])
@pytest.mark.parametrize("extra", [False, True])
def test_original_stack(f, args, extra):
    f.roster(extra)
    flags = ["-f", str(f.extra)] if extra and args in (BACK, RESTART) else []
    files = [f.env, f.base, f.dev, f.extra, *f.private.iterdir()]
    before = [p.stat().st_ctime_ns for p in files]
    r = f.run("--existing-only", *flags, *args)
    assert r.returncode == 0, r.stderr
    assert (f.root / "sent").read_text().splitlines() == [
        "compose",
        "-p",
        "aia-local",
        "--project-directory",
        str(f.wd),
        "--env-file",
        str(f.env),
        "-f",
        str(f.base),
        "-f",
        str(f.dev),
        *flags,
        *args,
    ]
    assert [p.stat().st_ctime_ns for p in files] == before


@pytest.mark.parametrize("name", (*ROLES, KEY, ".env", "base"))
@pytest.mark.parametrize("when", ["before", "during"])
def test_loss_is_never_repaired(f, name, when):
    path = {".env": f.env, "base": f.base}.get(name, f.private / name)
    f.vars["AIA_KEYCHECK_ONLY"] = "1"
    if when == "before":
        path.unlink()
    else:
        f.vars["LOSE"] = str(path)
    f.rejected()
    assert not path.exists()


@pytest.mark.parametrize("case", ["empty", "link", "directory_link", "legacy", "bad_password"])
def test_bad_files_stop_even_config(f, case):
    key = f.private / KEY
    if case == "empty":
        key.write_text("")
    elif case == "link":
        key.unlink()
        key.symlink_to(f.private / ROLES[0])
    elif case == "directory_link":
        f.private.rename(f.root / "real")
        f.private.symlink_to(f.root / "real", target_is_directory=True)
    elif case == "legacy":
        f.vars["APP_MASTER_KEY"] = f.values[0]
    else:
        (f.private / ROLES[0]).write_text("!")
    f.rejected()


@pytest.mark.parametrize(
    "old,new",
    [
        ("bind:false:", "bind:true:"),
        ("bind:false:", "volume:false:"),
        ("app_master_key|", "other|"),
        ("app_master_key|", "app_master_key|duplicate|"),
        ("|aia-local|", "|other|"),
        ("|api|", "|worker|"),
        ("running", "exited"),
        ("/deploy/compose|", "/other|"),
        ("/.env|", "/.else|"),
        (".dev.yml|", ".other.yml|"),
        ("original_pgdata", "other_pgdata"),
        ("original_redisdata", "other_redisdata"),
        ("0" * 64, "0" * 63 + "1"),
    ],
)
def test_mismatched_stack(f, old, new):
    f.rows.write_text(f.rows.read_text().replace(old, new, 1))
    f.rejected()


@pytest.mark.parametrize("case", ["drift", "missing", "unknown", "inspect_error", "daemon_error"])
def test_unprovable_stack(f, case):
    rows = f.rows.read_text()
    if case == "drift":
        (f.root / "drift").write_text(rows.replace("0" * 64, "f" * 64))
    elif case == "missing":
        f.rows.write_text(rows.split("\n", 1)[1])
    elif case == "unknown":
        f.rows.write_text(rows + rows.splitlines()[0] + "\n")
    else:
        f.vars["INSPECT_RC" if case == "inspect_error" else "INFO_RC"] = "1"
    f.rejected()


@pytest.mark.parametrize("args", [["-p", "other", *WEB], ["--resolve"], ["config"], ["up"], ["restart"], []])
def test_disallows_wider_scope(f, args):
    f.rejected(args)


def test_extra_requires_original_layer(f):
    f.rejected(["-f", str(f.extra), *BACK])
    f.roster(True)
    f.rejected(BACK)


def test_misplaced_flag_cannot_initialize(f):
    f.env.unlink()
    assert f.run("-f", str(f.extra), "--existing-only", *BACK).returncode != 0
    assert not f.env.exists()


def test_checked_mode_never_migrates_or_generates(f):
    f.vars.update(AIA_KEYCHECK_ONLY="1", APP_MASTER_KEY=f.values[0])
    (f.private / KEY).unlink()
    assert (
        f.run("--existing-only", f.private, f.env, "original", script="app-master-key-ensure.sh").returncode
        == 3
    )
    assert not (f.private / KEY).exists()


@pytest.mark.skipif(os.getuid() == 0, reason="requires unprivileged file permissions")
def test_legacy_comparison_never_uses_sudo(f):
    (f.private / KEY).chmod(0)
    f.vars["APP_MASTER_KEY"] = f.values[-1]
    f.rejected()


def test_compose_failure_propagates(f):
    f.vars["COMPOSE_RC"] = "42"
    assert f.run("--existing-only", *BACK).returncode == 42


def rollback_proof(f, command, forward=False, age=0):
    """Independent inputs in the original recovery card's formats, never read stub Docker."""

    def roster(i):
        return f"/aia-local-{SERVICES[i]}-1 {i:064x} sha256:{100 + i:064x} {START}\n"

    old = f"{7:064x}|sha256:{107:064x}|aia-local|nginx"
    recorded_forward = f"{8:064x}|sha256:{108:064x}|aia-local|nginx"
    (f.root / "apps.before").write_text("".join(map(roster, range(5))))
    (f.root / "db.before").write_text(roster(5) + roster(6))
    (f.root / "nginx.before").write_text(old + "\n")
    (f.root / "backup").write_text(BACK_IMAGE + "\n")
    # In a real card, select the saved signature indicated by successful front_state.
    signature = recorded_forward if forward else (f.root / "nginx.before").read_text().strip()
    cid, img, project, service = signature.split("|")
    assert service == "nginx"
    epoch = str(int(time.time()) - age)
    action, tag = ("backend", "-") if command == RESTART else ("frontend", BACK_IMAGE)
    records = [f"restore-v1|{epoch}|{action}|{project}|{tag}"]
    for source, names in (("apps.before", SERVICES[:5]), ("db.before", SERVICES[5:7])):
        raw = (f.root / source).read_text().splitlines()
        assert len(raw) == len(names)
        for expected, line in zip(names, raw):
            name, ident, image, start = line.split()
            assert name == f"/{project}-{expected}-1"
            records.append(f"{expected}|{ident}|{image}|{start if source == 'db.before' else '-'}")
    records.append(f"nginx|{cid}|{img}|-")
    digest = hashlib.sha256(("\n".join(records) + "\n").encode("ascii")).hexdigest()
    return ["--restore-existing", epoch, digest]


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("command", [RESTART, SWAP])
def test_fixed_rollback_with_partially_stopped_stack(f, forward, command):
    proof = rollback_proof(f, command, forward)
    f.roster(True, stopped=("api", "beat", "nginx"), replaced=forward)
    flags = ["-f", str(f.extra)] if command == RESTART else []
    f.rejected([*flags, *command])  # Ordinary maintenance cannot accept exited services.
    result = f.run("--existing-only", *proof, *flags, *command)
    assert result.returncode == 0, result.stderr
    sent = (f.root / "sent").read_text().splitlines()
    assert sent[-len(command) :] == command
    assert proof[-1] not in sent and proof[-1] not in result.stdout + result.stderr


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("index", [0, 1])
def test_rollback_rejects_any_replaced_id_or_image(f, service, index):
    proof = rollback_proof(f, RESTART)
    rows = f.rows.read_text().splitlines()
    n = SERVICES.index(service)
    fields = rows[n].split("|")
    fields[index] = ("sha256:" if index == 1 else "") + "f" * 64
    rows[n] = "|".join(fields)
    f.rows.write_text("\n".join(rows) + "\n")
    f.rejected([*proof, *RESTART])


@pytest.mark.parametrize(
    "case",
    [
        "exited_pg",
        "exited_redis",
        "restarted_pg",
        "paused",
        "restarting",
        "created",
        "unknown_front",
        "wrong_tag",
        "bad_project",
        "bad_source",
        "no_file",
        "late",
        "future",
        "bad_hash",
        "wrong_command",
        "config",
        "missing_hash",
    ],
)
def test_restore_denies(f, case):
    proof = rollback_proof(f, SWAP, age={"late": 30, "future": -120}.get(case, 0))
    command = SWAP
    text = f.rows.read_text()
    if case in ("exited_pg", "exited_redis"):
        f.roster(False, stopped=("postgres" if case == "exited_pg" else "redis",))
    elif case == "restarted_pg":
        f.rows.write_text(
            text.replace(
                START + "|running|aia-local|postgres",
                START.replace("2026", "2027") + "|running|aia-local|postgres",
            )
        )
    elif case in ("paused", "restarting", "created"):
        f.rows.write_text(text.replace("running", case, 1))
    elif case == "unknown_front":
        f.roster(False, replaced=True)
    elif case == "wrong_tag":
        (f.root / "backup").write_text(f"sha256:{888:064x}\n")
    elif case == "bad_project":
        f.rows.write_text(text.replace("|aia-local|", "|other|"))
    elif case == "bad_source":
        f.rows.write_text(text.replace("bind:false:", "bind:true:"))
    elif case == "no_file":
        (f.private / ROLES[2]).unlink()
    elif case == "bad_hash":
        proof[-1] = "f" * 64
    elif case == "wrong_command":
        command = RESTART
    elif case == "config":
        command = WEB
    elif case == "missing_hash":
        proof.pop()
    f.rejected([*proof, *command])
