"""Exercise the real wrapper with synthetic files and a Docker stub only."""

import hashlib
import os
import secrets
import shutil
import subprocess
import time

import pytest

from conftest import REPO


APP_SERVICES = ("api", "worker", "beat", "signal-rt", "ingest")
SERVICES = (*APP_SERVICES, "postgres", "redis", "nginx")
START = "2026-01-02T03:04:05.987654321Z"
BACK_IMAGE = f"sha256:{999:064x}"
ROLES = ("db_password_aia_api", "db_password_aia_ingest", "db_password_aia_maint")
KEY = "app_master_key"
AMOUNT = "docker-compose.amount-evidence.yml"
BACK = "config --images ingest".split()
WEB = "config --images nginx".split()
RESTART = "restart -t 30 api worker beat signal-rt ingest".split()
SWAP = "up -d --no-deps --pull never --no-build --force-recreate nginx".split()

STUB = r"""#!/bin/bash
set -eu
cd "$FIXTURE"
echo "$1" >>calls
case "$1" in
  ps)
    if [[ "$*" = *'label=com.docker.compose.service=worker'* ]]; then
      awk -F'|' '$6 == "worker" { print $1 }' rows
    else
      cut -d '|' -f1 rows
    fi ;;
  container)
    [[ "$2" = inspect && "$3" = --format && "$#" = "$((4 + $(wc -l < rows)))" ]] || exit 98
    [[ "$4" = *'.Mounts'* && "$4" = *'.RW'* && "$4" = *'.Source'* ]] || exit 97
    cat rows
    if [ -e drift ]; then mv drift rows; fi
    if [ -n "$LOSE" ]; then rm -f "$LOSE"; fi
    exit "$INSPECT_RC" ;;
  info)
    if [ -e drift_tag ]; then mv drift_tag backup; fi
    exit "$INFO_RC" ;;
  image) [[ "$*" = 'image inspect -f {{.Id}} aia-frontend:aia-local' || "$*" = 'image inspect -f {{.Id}} aia-backend:aia-local' ]] || exit 96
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

    def roster(self, extra, stopped=(), replaced=False, amount_services=()):
        lines = []
        for i, service in enumerate(SERVICES):
            layers = f"{self.base},{self.dev}"
            if extra and service in ("api", "ingest"):
                layers += f",{self.extra}"
            if service in amount_services:
                layers += f",{self.wd / AMOUNT}"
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

    def run(self, *args, script="compose.sh", cwd=None):
        r = subprocess.run(
            ["bash", self.scripts / script, *args],
            capture_output=True,
            text=True,
            env=self.vars,
            cwd=cwd,
            timeout=10,
        )
        assert not (self.root / "forbidden").exists()
        assert not any(v in r.stdout + r.stderr for v in self.values)
        return r

    def rejected(self, args=WEB):
        if not args or args[0] not in ("--restore-existing", "--forward-existing"):
            command = args[2:] if args[:1] == ["-f"] else args
            args = [*card_proof(self, command, phase="forward"), *args]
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
    r = f.run("--existing-only", *card_proof(f, args, phase="forward"), *flags, *args)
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


@pytest.mark.parametrize("args", [WEB, BACK, SWAP, RESTART])
@pytest.mark.parametrize("extra", [False, True])
def test_original_stack_with_amount_evidence_label(f, args, extra):
    # An exact base/dev-only check rejects these existing app containers.
    f.roster(extra, amount_services=APP_SERVICES)
    flags = ["-f", str(f.extra)] if extra and args in (BACK, RESTART) else []
    r = f.run("--existing-only", *card_proof(f, args, phase="forward"), *flags, *args)
    assert r.returncode == 0, r.stderr
    assert (f.root / "sent").read_text().splitlines()[7:] == [
        "-f", str(f.base), "-f", str(f.dev), *flags, *args,
    ]


def test_amount_evidence_label_on_all_new_containers(f):
    # Compose stamps the project-wide file list even on nginx and postgres.
    f.roster(False, amount_services=SERVICES)
    r = f.run("--existing-only", *card_proof(f, RESTART, phase="forward"), *RESTART)
    assert r.returncode == 0, r.stderr
    assert (f.root / "sent").read_text().splitlines()[-len(RESTART):] == RESTART


@pytest.mark.parametrize("service", [*APP_SERVICES, "postgres", "nginx"])
@pytest.mark.parametrize("case", ["other", "wrong_dir", "not_last", "relative", "duplicate", "after_amount"])
def test_amount_evidence_label_requires_exact_final_path(f, service, case):
    # Accepting any suffix, comparing basenames, or removing every occurrence would let these labels through.
    f.roster(True, amount_services=SERVICES)
    rows = [row.split("|") for row in f.rows.read_text().splitlines()]
    fields = next(row for row in rows if row[5] == service)
    original, amount = fields[8].rsplit(",", 1)
    fields[8] = {
        "other": f"{original},{f.extra.with_name('unknown.yml')}",
        "wrong_dir": f"{original},{f.root / AMOUNT}",
        "not_last": fields[8].replace(f"{f.base},", f"{f.base},{amount},").removesuffix(f",{amount}"),
        "relative": f"{original},{AMOUNT}",
        "duplicate": f"{original},{amount},{amount}",
        "after_amount": f"{original},{amount},{f.extra.with_name('unknown.yml')}",
    }[case]
    f.rows.write_text("\n".join("|".join(row) for row in rows) + "\n")
    f.rejected(["-f", str(f.extra), *BACK])


def test_frontend_maintenance_rejects_misordered_app_label(f):
    # Treating everything past base/dev as the old manual overlay would accept an amount layer before it.
    f.roster(True, amount_services=APP_SERVICES)
    amount = f.wd / AMOUNT
    f.rows.write_text(f.rows.read_text().replace(f",{f.extra},{amount}|", f",{amount},{f.extra}|"))
    f.rejected(WEB)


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
    assert f.run("--existing-only", *card_proof(f, BACK, phase="forward"), *BACK).returncode == 42


def card_proof(f, command, replaced=False, age=0, phase="restore"):
    """Independent inputs in the original recovery card's formats, never read stub Docker."""

    def roster(i):
        return f"/aia-local-{SERVICES[i]}-1 {i:064x} sha256:{100 + i:064x} {START}\n"

    old = f"{7:064x}|sha256:{107:064x}|aia-local|nginx"
    recorded_forward = f"{8:064x}|sha256:{108:064x}|aia-local|nginx"
    (f.root / "apps.before").write_text("".join(map(roster, range(5))))
    (f.root / "db.before").write_text(roster(5) + roster(6))
    (f.root / "nginx.before").write_text(old + "\n")
    # In a real card, select the saved signature indicated by successful front_state.
    signature = recorded_forward if replaced else (f.root / "nginx.before").read_text().strip()
    cid, img, project, service = signature.split("|")
    assert service == "nginx"
    epoch = str(int(time.time()) - age)
    action = "backend" if command in (RESTART, BACK) else "frontend"
    if command in (WEB, BACK):
        action = "query-" + action
    if phase == "forward":
        tag = f"sha256:{108 if command == SWAP else 107:064x}"
    else:
        tag = "-" if command == RESTART else BACK_IMAGE
    (f.root / "backup").write_text(tag + "\n")
    records = [f"{phase}-v1|{epoch}|{action}|{project}|{tag}"]
    for source, names in (("apps.before", SERVICES[:5]), ("db.before", SERVICES[5:7])):
        raw = (f.root / source).read_text().splitlines()
        assert len(raw) == len(names)
        for expected, line in zip(names, raw):
            name, ident, image, start = line.split()
            assert name == f"/{project}-{expected}-1"
            records.append(f"{expected}|{ident}|{image}|{start if source == 'db.before' else '-'}")
    records.append(f"nginx|{cid}|{img}|-")
    digest = hashlib.sha256(("\n".join(records) + "\n").encode("ascii")).hexdigest()
    return [f"--{phase}-existing", epoch, digest]


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("command", [RESTART, SWAP])
def test_fixed_rollback_with_partially_stopped_stack(f, forward, command):
    f.roster(True, stopped=("api", "beat", "nginx"), replaced=forward)
    flags = ["-f", str(f.extra)] if command == RESTART else []
    f.rejected([*flags, *command])  # Ordinary maintenance cannot accept exited services.
    proof = card_proof(f, command, forward)
    result = f.run("--existing-only", *proof, *flags, *command)
    assert result.returncode == 0, result.stderr
    sent = (f.root / "sent").read_text().splitlines()
    assert sent[-len(command) :] == command
    assert proof[-1] not in sent and proof[-1] not in result.stdout + result.stderr


@pytest.mark.parametrize("phase", ["forward", "restore"])
@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("index", [0, 1])
def test_rejects_any_replaced_id_or_image(f, service, index, phase):
    proof = card_proof(f, SWAP, phase=phase)
    rows = f.rows.read_text().splitlines()
    n = SERVICES.index(service)
    fields = rows[n].split("|")
    fields[index] = ("sha256:" if index == 1 else "") + "f" * 64
    rows[n] = "|".join(fields)
    f.rows.write_text("\n".join(rows) + "\n")
    f.rejected([*proof, *SWAP])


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
    proof = card_proof(f, SWAP, age={"late": 30, "future": -120}.get(case, 0))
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


@pytest.mark.parametrize("phase", ["forward", "restore"])
@pytest.mark.parametrize("command", [RESTART, SWAP])
def test_maintenance_from_verified_external_tools(f, phase, command):
    tools = f.root / "tools/deploy/scripts"
    shutil.copytree(f.scripts, tools)
    for script in ("compose.sh", "app-master-key-ensure.sh"):
        shutil.copyfile(f.bin / "sudo", f.scripts / script)  # trap any use of old code
    f.scripts = tools
    proof = card_proof(f, command, phase=phase)
    args = ["--existing-only", *proof, "--stack-cwd", *command]
    assert f.run(*args, cwd=tools.parent.parent).returncode != 0
    assert not (tools.parent / "env").exists()
    r = f.run(*args, cwd=f.deploy.parent)
    assert r.returncode == 0, r.stderr
    sent = (f.root / "sent").read_text().splitlines()
    assert sent[4] == str(f.wd) and sent[6] == str(f.env)


@pytest.mark.parametrize(
    "case", ["tag_name", "wrong_image", "drift_tag", "pg_epoch", "missing", "query", "direction", "late"]
)
def test_forward_requires_bound_card(f, case):
    proof = card_proof(f, WEB if case == "query" else SWAP, phase="forward", age=30 if case == "late" else 0)
    if case == "tag_name":
        f.vars["AIA_FRONTEND_IMAGE"] = "other"
    elif case in ("wrong_image", "drift_tag"):
        (f.root / ("backup" if case == "wrong_image" else "drift_tag")).write_text(BACK_IMAGE)
    elif case == "pg_epoch":
        f.rows.write_text(f.rows.read_text().replace(START, START.replace("2026", "2027")))
    elif case == "missing":
        proof = []
    elif case == "direction":
        proof[0] = "--restore-existing"
    assert f.run("--existing-only", *proof, *SWAP).returncode != 0
    assert not (f.root / "sent").exists()


def test_explicit_registered_extra_is_counted_once(f):
    # The caller's pinned -f may already name the registered layer.
    f.extra = f.wd / AMOUNT
    f.extra.write_text("# synthetic overlay\n")
    f.roster(True, amount_services=["worker"])
    flags = ["-f", str(f.extra)]
    result = f.run("--existing-only", *card_proof(f, BACK, phase="forward"), *flags, *BACK)
    assert result.returncode == 0, result.stderr
    assert (f.root / "sent").read_text().splitlines()[7:] == ["-f", str(f.base), "-f", str(f.dev), *flags, *BACK]


S2_ACTION = "s2-worker-recreate-1210"
S2_IMAGE = f"sha256:{101:064x}"
S2_UP = [*SWAP[:-1], "worker"]


@pytest.fixture
def s2(f):
    amount = f.root / "amount-evidence-env.compose.yml"
    d1 = f.root / "d1-override.yml"
    layer = f.wd / "docker-compose.s2-tdx-client.yml"
    for path in (amount, d1, layer):
        path.write_text("# synthetic\n")
    gate = f.root / "aia-maintenance/s2-worker-1210"
    gate.parent.mkdir(mode=0o700)
    gate.mkdir(mode=0o700)
    script = f.scripts / "compose.sh"
    # Relocate only the literal production paths and gate owner to this isolated fixture.
    body = script.read_text()
    for setting, value in {
        "s2_root": f.deploy.parent,
        "s2_amount": amount,
        "s2_d1": d1,
        "s2_gate": gate,
        "s2_gate_uid": os.getuid(),
    }.items():
        line = next(line for line in body.splitlines() if line.startswith(f"  {setting}="))
        body = body.replace(line, f"  {setting}={value}")
    script.write_text(body)
    f.env.write_text(f.env.read_text().replace("AIA_VOLUME_PREFIX=original", "AIA_VOLUME_PREFIX=aia-local"))
    rows = [line.split("|") for line in f.rows.read_text().splitlines()]
    rows[0][8] += f",{d1},{amount}"
    rows[1][8] += f",{amount}"
    rows[1][-1:] = ["volume:false:aia-local_aia_receipts", ""]
    rows[4][8] += f",{d1}"
    f.rows.write_text("\n".join("|".join(row).replace(":original_", ":aia-local_") for row in rows) + "\n")
    return f, gate, amount, layer


def s2_ready(gate, phase):
    permit = gate / f"{phase}.ready"
    permit.write_text(S2_IMAGE + "\n")
    permit.chmod(0o400)
    return permit


def s2_proof(f, phase, *, worker="original"):
    epoch = int(time.time())
    records = [f"{phase}-v1|{epoch}|s2-worker|aia-local|{S2_IMAGE}"]
    for i, service in enumerate(SERVICES):
        if service == "worker" and worker == "missing":
            records.append("worker|missing|-|-")
        else:
            container = 9 if service == "worker" and worker == "replaced" else i
            records.append(f"{service}|{container:064x}|sha256:{100 + i:064x}|{START}")
    (f.root / "backup").write_text(S2_IMAGE + "\n")
    digest = hashlib.sha256(("\n".join(records) + "\n").encode()).hexdigest()
    return "--existing-only", f"--{phase}-existing", str(epoch), digest


def test_s2_worker_recreate_is_fixed_and_one_shot(s2):
    f, gate, amount, layer = s2
    s2_ready(gate, "forward")
    result = f.run(*s2_proof(f, "forward"), S2_ACTION)
    assert result.returncode == 0, result.stderr
    assert (f.root / "sent").read_text().splitlines() == [
        "compose", "-p", "aia-local", "--project-directory", str(f.wd), "--env-file", str(f.env),
        "-f", str(f.base), "-f", str(f.dev), "-f", str(amount), "-f", str(layer), *S2_UP,
    ]
    assert (gate / "forward.used").is_dir()
    retry = f.run(*s2_proof(f, "forward"), S2_ACTION)
    assert retry.returncode == 2 and "已消耗" in retry.stderr
    assert (f.root / "calls").read_text().splitlines().count("compose") == 1


@pytest.mark.parametrize("worker", ["original", "replaced", "missing"])
def test_s2_worker_rollback_only_applies_original_layers(s2, worker):
    f, gate, amount, layer = s2
    s2_ready(gate, "restore")
    proof = s2_proof(f, "restore", worker=worker)
    denied = f.run(*proof, S2_ACTION)
    assert denied.returncode == 2 and "未使用" in denied.stderr
    (gate / "forward.used").mkdir()
    rows = f.rows.read_text().splitlines()
    if worker == "replaced":
        fields = rows[1].split("|")
        fields[0] = f"{9:064x}"
        fields[3] = "exited"
        fields[8] += f",{layer}"
        fields[-1:] = ["volume:false:aia-local_s2_tdx_client", ""]
        rows[1] = "|".join(fields)
    elif worker == "missing":
        del rows[1]
    f.rows.write_text("\n".join(rows) + "\n")
    result = f.run(*proof, S2_ACTION)
    assert result.returncode == 0, result.stderr
    assert (f.root / "sent").read_text().splitlines()[7:] == [
        "-f", str(f.base), "-f", str(f.dev), "-f", str(amount), *S2_UP,
    ]
    assert (gate / "restore.used").is_dir()
    assert f.run(*proof, S2_ACTION).returncode == 2
    assert (f.root / "calls").read_text().splitlines().count("compose") == 1


@pytest.mark.parametrize("case", ["service", "options", "overlay", "mount", "tag", "closed", "absent", "mode"])
def test_s2_worker_rejects_expanded_scope_or_missing_authorization(s2, case):
    f, gate, amount, layer = s2
    proof = s2_proof(f, "forward")
    permit = s2_ready(gate, "forward") if case != "absent" else None
    args = [S2_ACTION]
    if case == "service":
        args = [*S2_UP[:-1], "ingest"]
    elif case == "options":
        args += ["--no-deps", "worker"]
    elif case == "overlay":
        args = ["-f", str(layer), S2_ACTION]
    elif case == "mount":
        f.rows.write_text(f.rows.read_text().replace("volume:false:aia-local_aia_receipts", "volume:true:aia-local_aia_receipts"))
    elif case == "tag":
        (f.root / "backup").write_text(BACK_IMAGE + "\n")
    elif case == "closed":
        (gate / "closed").mkdir()
    elif case == "mode":
        permit.chmod(0o600)
    assert f.run(*proof, *args).returncode == 2
    assert not (f.root / "sent").exists()
    assert not (gate / "forward.used").exists()


def test_s2_worker_docker_failure_consumes_forward_only(s2):
    f, gate, _, _ = s2
    s2_ready(gate, "forward")
    f.vars["COMPOSE_RC"] = "42"
    proof = s2_proof(f, "forward")
    assert f.run(*proof, S2_ACTION).returncode == 42
    assert f.run(*proof, S2_ACTION).returncode == 2
    assert (gate / "forward.used").is_dir()
    assert not (gate / "restore.used").exists()
