"""The Kubernetes manifests (deploy/k8s/): what must hold without a cluster. CI's `k8s` job deploys them on kind and
runs the smoke test (scripts/k8s.py smoke) for what only a cluster can show."""

import argparse
import copy
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from atlas_realms.regions import db_name, load

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "deploy" / "k8s"
OVERLAY = K8S / "overlays" / "dev"
sys.path.insert(0, str(ROOT / "scripts"))
import k8s  # noqa: E402


def docs() -> list[dict]:
    out = []
    for f in sorted(K8S.rglob("*.yaml")):
        out += [d for d in yaml.safe_load_all(f.read_text()) if d and d.get("kind") != "Kustomization"]
    return out


def of(kind: str) -> list[dict]:
    return [d for d in docs() if d["kind"] == kind]


def pod_specs() -> list[tuple[str, dict]]:
    out = []
    for d in docs():
        if d["kind"] in ("Deployment", "Job"):
            out.append((d["metadata"]["name"], d["spec"]["template"]))
    return out


def test_the_committed_regions_manifest_is_current():
    """regions.yaml is generated from regions.txt (make k8s-regions); a hand edit or a forgotten regeneration fails."""
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "k8s.py"), "regions", "--check"], capture_output=True)
    assert r.returncode == 0, r.stderr.decode()


def test_every_region_is_an_arena_region_with_its_own_database_and_one_worker():
    regions = k8s.read_regions()
    assert len(regions) >= 2 and set(regions) <= set(load())
    dbs = [(d["metadata"]["labels"]["realms.dragonhound.dev/region"], d["spec"]) for d in of("Database")]
    assert sorted(r for r, _ in dbs) == sorted(regions)  # exactly one each: a second for a region fails too
    for r, spec in dbs:
        assert spec["name"] == db_name(r) and spec["cluster"]["name"] == "realms-db"
        assert [e["name"] for e in spec["extensions"]] == list(k8s.EXTENSIONS)
        assert spec["databaseReclaimPolicy"] == "retain"  # deleting the resource never drops a world
    workers = [d for d in of("Deployment") if d["metadata"]["labels"]["app.kubernetes.io/name"] == "realms-tick"]
    assert sorted(w["metadata"]["labels"]["realms.dragonhound.dev/region"] for w in workers) == sorted(regions)
    for w in workers:
        region = w["metadata"]["labels"]["realms.dragonhound.dev/region"]
        assert w["spec"]["replicas"] == 1 and w["spec"]["strategy"]["type"] == "Recreate"  # never two at once
        cmd = w["spec"]["template"]["spec"]["containers"][0]["command"]
        assert cmd[cmd.index("--region") + 1] == region and "--loop" in cmd
    assert of("ConfigMap")[0]["data"]["regions"] == ",".join(regions)


def test_render_refuses_a_region_the_arena_doesnt_have():
    with pytest.raises(ValueError, match="not in arena/regions.json"):
        k8s.render(["cook-strait", "atlantis"])


SECRETISH = re.compile(r"pass(?:word)?|secret|token|credential|(?:^|_)pwd(?:$|_)", re.I)


def secret_leaks(node, where: str = "") -> list[str]:
    """Literal credentials anywhere in a manifest: an env var named like a password with a `value` (only `valueFrom`
    with a `secretKeyRef` is allowed), or any mapping key named like one holding a literal (ConfigMap data and the like).
    """
    out = []
    if isinstance(node, dict):
        name = node.get("name")
        literal = "value" in node or ("valueFrom" in node and "secretKeyRef" not in node["valueFrom"])
        if isinstance(name, str) and SECRETISH.search(name) and literal:
            out.append(f"{where}: {name} is not from a secretKeyRef")
        for k, v in node.items():
            if (
                isinstance(k, str)
                and SECRETISH.search(k)
                and isinstance(v, (str, int, float))
                and not isinstance(v, bool)
            ):
                out.append(f"{where}.{k}: a literal")
            out += secret_leaks(v, f"{where}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out += secret_leaks(v, f"{where}[{i}]")
    return out


def test_no_secret_is_committed():
    """The database owner's password is created out of band (scripts/k8s.py deploy, docs/deploy.md)."""
    assert of("Secret") == []
    manifests = docs()
    assert "PGPASSWORD" in "\n".join(f.read_text() for f in K8S.rglob("*.yaml"))  # the env var exists, from a Secret
    assert [leak for d in manifests for leak in secret_leaks(d, d.get("metadata", {}).get("name", d["kind"]))] == []


@pytest.mark.parametrize(
    "doc",
    [
        {"env": [{"name": "PGPASSWORD", "value": "hunter2"}]},
        {"env": [{"name": "POSTGRES_PASSWORD", "valueFrom": {"configMapKeyRef": {"name": "c", "key": "p"}}}]},
        {"kind": "ConfigMap", "data": {"PGPASSWORD": "hunter2"}},
        {"kind": "ConfigMap", "data": {"db_password": "hunter2"}},
    ],
)
def test_the_secret_check_catches_a_literal_credential(doc):
    assert secret_leaks(doc)


def test_every_pod_is_unprivileged_bounded_and_pinned_at_deploy():
    for name, tmpl in pod_specs():
        spec = tmpl["spec"]
        assert spec["automountServiceAccountToken"] is False, name
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        for c in spec.get("initContainers", []) + spec["containers"]:
            # A placeholder, replaced by the image-id tag `scripts/k8s.py pin` writes: never a floating tag.
            # Tick workers use a versioned tag and Always; IfNotPresent would reuse a cached copy of it.
            if name.startswith("realms-tick-"):
                assert c["image"] == f"{k8s.APP_IMAGE}:{k8s.APP_PLACEHOLDER_TAG}", (name, c["image"])
                assert c["imagePullPolicy"] == "Always"
            else:
                assert c["image"] == "atlas-realms:unpinned", (name, c["image"])
                assert c["imagePullPolicy"] == "IfNotPresent"
            assert {"cpu", "memory"} <= set(c["resources"]["requests"]), name
            assert "memory" in c["resources"]["limits"], name
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True, name
            assert sc["capabilities"]["drop"] == ["ALL"], name
    assert of("Cluster")[0]["spec"]["imageName"] == "atlas-realms-db:unpinned"
    assert "latest" not in "\n".join(f.read_text() for f in K8S.rglob("*.yaml"))


def test_tick_workers_pin_a_versioned_tag_and_do_not_reuse_a_cached_image():
    """regions.yaml must not pair a reusable tag with IfNotPresent.

    Applying the overlay (or a node that already has `atlas-realms:unpinned`) would start that
    cached image and never pull, so a rollout can run a stale tick worker while the migrate job
    runs another build. The committed tag is a version `scripts/k8s.py pin` substitutes, and
    Always matches a tag that is not a digest. The pin overlay then sets IfNotPresent, which
    matches the immutable image-id tag make k8s-up has already loaded.
    """
    workers = [d for d in of("Deployment") if d["metadata"]["labels"].get("app.kubernetes.io/name") == "realms-tick"]
    assert workers
    for w in workers:
        spec = w["spec"]["template"]["spec"]
        for c in spec.get("initContainers", []) + spec["containers"]:
            image, policy = c["image"], c.get("imagePullPolicy")
            assert image != "atlas-realms:unpinned"
            assert "@" in image or image.rsplit(":", 1)[-1] not in {"", "latest", "unpinned"}
            if "@" in image:
                assert image.rsplit("@", 1)[-1].startswith("sha256:") and policy == "IfNotPresent"
            else:
                tag = image.rsplit(":", 1)[-1]
                assert tag[:1].isdigit() and tag not in {"unpinned", "latest"}
                assert policy == "Always", (w["metadata"]["name"], image, policy)
    pinned = yaml.safe_load(
        k8s.pinned_kustomization(OVERLAY, k8s.PINNED, "atlas-realms:0123456789ab", "atlas-realms-db:ba9876543210")
    )
    tick = [
        p for p in pinned["patches"] if p.get("target", {}).get("labelSelector") == "app.kubernetes.io/name=realms-tick"
    ]
    assert tick and tick[0]["patch"].count("value: IfNotPresent") == 2


def test_the_pinned_overlay_replaces_both_placeholders(tmp_path):
    text = k8s.pinned_kustomization(OVERLAY, k8s.PINNED, "atlas-realms:0123456789ab", "atlas-realms-db:ba9876543210")
    pinned = yaml.safe_load(text)
    assert pinned["resources"] == ["../../deploy/k8s/overlays/dev"]
    assert pinned["images"] == [{"name": "atlas-realms", "newTag": "0123456789ab"}]
    assert "atlas-realms-db:ba9876543210" in pinned["patches"][0]["patch"]


def test_the_pinned_db_image_stays_a_yaml_string_when_the_ref_has_yaml_syntax():
    """A db ref with YAML-significant characters must still load as the image string, not a comment or another type."""
    db = "atlas-realms-db:18.1-deadbeef # not-a-comment"
    pinned = yaml.safe_load(k8s.pinned_kustomization(OVERLAY, k8s.PINNED, "atlas-realms:0123456789ab", db))
    patch = yaml.safe_load(pinned["patches"][0]["patch"])
    assert patch[0]["value"] == db


def _policy_key(meta: dict) -> str:
    """A NetworkPolicy's identity: the name, qualified by namespace when the manifest sets one.

    Names are unique per namespace, not cluster-wide, so `default-deny` in two namespaces is two policies."""
    ns = meta.get("namespace") or ""
    name = meta["name"]
    return f"{ns}/{name}" if ns else name


def by_name(policies: list[dict]) -> dict[str, dict]:
    """NetworkPolicy specs by namespace and name. A name reused inside one namespace hides the earlier policy."""
    keys = [_policy_key(p["metadata"]) for p in policies]
    reused = sorted({k for k in keys if keys.count(k) > 1})
    assert not reused, f"NetworkPolicy names used more than once: {reused}"
    return dict(zip(keys, (p["spec"] for p in policies), strict=True))


def policy_types(spec: dict) -> list[str]:
    """A policy's types as Kubernetes reads them: left out, it is an Ingress policy (plus Egress with egress rules)."""
    return spec.get("policyTypes") or ["Ingress", *(["Egress"] if spec.get("egress") else [])]


def test_policy_types_default_as_kubernetes_does_and_a_reused_name_fails():
    assert policy_types({"ingress": [{}]}) == ["Ingress"]
    assert policy_types({"egress": [{}]}) == ["Ingress", "Egress"]
    assert policy_types({"policyTypes": ["Egress"]}) == ["Egress"]
    across = [{"metadata": {"name": "a", "namespace": ns}, "spec": {"ns": ns}} for ns in ("x", "y")]
    assert by_name(across) == {"x/a": {"ns": "x"}, "y/a": {"ns": "y"}}
    twice = [{"metadata": {"name": "a", "namespace": "x"}, "spec": {}} for _ in ("one", "two")]
    with pytest.raises(AssertionError, match="used more than once"):
        by_name(twice)


def test_only_db_clients_reach_postgres_and_nothing_reaches_the_workers():
    policies = by_name(of("NetworkPolicy"))
    deny = policies["default-deny-ingress"]
    assert deny["podSelector"] == {} and deny["policyTypes"] == ["Ingress"] and "ingress" not in deny
    assert db_ingress_problems(policies) == []
    # Exactly the API, the workers and the migrate job carry the db-client label.
    clients = sorted(
        name
        for name, tmpl in pod_specs()
        if tmpl["metadata"]["labels"].get("realms.dragonhound.dev/db-client") == "true"
    )
    assert clients == sorted(["realms-api", "realms-migrate", *(f"realms-tick-{r}" for r in k8s.read_regions())])
    # No ingress rule and no Service selects a worker, by whatever labels the worker pods carry.
    workers = [tmpl["metadata"]["labels"] for name, tmpl in pod_specs() if name.startswith("realms-tick-")]
    assert workers
    for name, p in policies.items():
        if "Ingress" in policy_types(p) and p.get("ingress"):
            assert not any(selects(p.get("podSelector", {}), labels) for labels in workers), name
    for s in of("Service"):
        selector = s["spec"].get("selector")
        assert not selector or not any(selects({"matchLabels": selector}, labels) for labels in workers), s


DB_POD = {"cnpg.io/cluster": "realms-db"}  # the labels CNPG puts on the realms-db instances
DB_PEERS = [
    {"podSelector": {"matchLabels": {"realms.dragonhound.dev/db-client": "true"}}},  # the db clients
    {"podSelector": {"matchLabels": DB_POD}},  # its own instances
    {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "cnpg-system"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "cloudnative-pg"}},
    },  # the operator
]


def db_ingress_problems(policies: dict[str, dict]) -> list[str]:
    """What opens Postgres to more than the db clients, its own instances and the operator. NetworkPolicies add up,
    so every policy that selects the database pods counts, not only `realms-db-ingress`; and a rule with an empty or
    missing `from` admits every source."""
    problems = []
    ingress = policies.get("realms-db-ingress")
    if ingress is None or not selects(ingress["podSelector"], DB_POD):
        problems.append("realms-db-ingress does not select the realms-db pods")
    sources = []
    for name, p in policies.items():
        if "Ingress" not in policy_types(p) or not p.get("ingress") or not selects(p.get("podSelector", {}), DB_POD):
            continue
        for rule in p["ingress"]:
            if not rule.get("from"):
                problems.append(f"{name}: an ingress rule without `from` admits every pod")
            # Exactly these peers, each fully specified: an extra one (`podSelector: {}`, a bare namespaceSelector,
            # an ipBlock) or a loosened one would open Postgres to more pods.
            sources += rule.get("from") or []
            problems += [
                f"{name}: peer {peer} is not a db client" for peer in rule.get("from") or [] if peer not in DB_PEERS
            ]
    for peer, who in zip(DB_PEERS, ("the db clients", "its own instances", "the operator"), strict=True):
        if peer not in sources:
            problems.append(f"no policy lets {who} reach Postgres")
    return problems


def test_the_postgres_check_catches_an_open_rule_and_an_additive_policy():
    policies = by_name(of("NetworkPolicy"))
    assert db_ingress_problems(policies) == []
    open_rule = copy.deepcopy(policies)
    open_rule["realms-db-ingress"]["ingress"].append({"from": []})
    assert db_ingress_problems(open_rule) == ["realms-db-ingress: an ingress rule without `from` admits every pod"]
    for selector in ({}, {"matchLabels": DB_POD}):
        extra = {
            **policies,
            "allow-all": {
                "podSelector": selector,
                "policyTypes": ["Ingress"],
                "ingress": [{"from": [{"podSelector": {}}]}],
            },
        }
        assert db_ingress_problems(extra) == ["allow-all: peer {'podSelector': {}} is not a db client"], selector
    # No policyTypes is still an Ingress policy to Kubernetes, so it still counts.
    untyped = {**policies, "allow-all": {"podSelector": {}, "ingress": [{"from": [{"podSelector": {}}]}]}}
    assert db_ingress_problems(untyped) == ["allow-all: peer {'podSelector': {}} is not a db client"]


@pytest.mark.parametrize(("lost", "who"), [(1, "its own instances"), (2, "the operator")])
def test_the_postgres_check_wants_every_expected_peer(lost, who):
    policies = copy.deepcopy(by_name(of("NetworkPolicy")))
    for rule in policies["realms-db-ingress"]["ingress"]:
        rule["from"] = [peer for peer in rule["from"] if peer != DB_PEERS[lost]]
    assert f"no policy lets {who} reach Postgres" in db_ingress_problems(policies)


def test_a_policy_with_no_pod_selector_is_reported_instead_of_raising():
    policies = {
        "realms-db-ingress": {
            "podSelector": {"matchLabels": DB_POD},
            "policyTypes": ["Ingress"],
            "ingress": [{"from": list(DB_PEERS)}],
        },
        "bare": {"policyTypes": ["Ingress"], "ingress": [{"from": [{"podSelector": {}}]}]},
    }
    assert db_ingress_problems(policies) == ["bare: peer {'podSelector': {}} is not a db client"]


def selects(selector: dict, labels: dict) -> bool:
    """Whether a Kubernetes label selector matches a pod's labels (`{}` matches every pod)."""
    if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
        return False
    for e in selector.get("matchExpressions", []):
        key, op, values = e["key"], e["operator"], e.get("values", [])
        if not {"In": key in labels and labels[key] in values, "NotIn": labels.get(key) not in values,
                "Exists": key in labels, "DoesNotExist": key not in labels}[op]:  # fmt: skip
            return False
    return True


def test_the_selector_check_sees_every_way_to_select_a_worker():
    worker = {"app.kubernetes.io/name": "realms-tick", "app.kubernetes.io/part-of": "atlas-realms"}
    assert selects({}, worker)
    assert selects({"matchLabels": {"app.kubernetes.io/part-of": "atlas-realms"}}, worker)
    assert selects({"matchExpressions": [{"key": "app.kubernetes.io/name", "operator": "Exists"}]}, worker)
    assert selects({"matchExpressions": [{"key": "app.kubernetes.io/name", "operator": "In",
                                          "values": ["realms-tick", "realms-api"]}]}, worker)  # fmt: skip
    assert not selects({"matchLabels": {"app.kubernetes.io/name": "realms-api"}}, worker)
    assert not selects({"matchExpressions": [{"key": "app.kubernetes.io/name", "operator": "NotIn",
                                              "values": ["realms-tick"]}]}, worker)  # fmt: skip


def test_the_api_is_ready_only_on_health_and_alive_without_it():
    """/health is 503 until the regions are migrated and seeded: right for readiness, fatal as a liveness probe."""
    api = next(d for d in of("Deployment") if d["metadata"]["name"] == "realms-api")
    c = api["spec"]["template"]["spec"]["containers"][0]
    assert c["readinessProbe"]["httpGet"]["path"] == "/health"
    assert liveness_problems(c.get("livenessProbe")) == []
    hpa = of("HorizontalPodAutoscaler")[0]["spec"]
    assert hpa["scaleTargetRef"]["name"] == "realms-api" and hpa["maxReplicas"] > 1


def liveness_problems(probe: dict | None) -> list[str]:
    """Why a liveness probe would restart the API while the regions are still being prepared: missing, or reaching
    /health by any route (httpGet, an exec'd curl, anything that names it)."""
    if not probe:
        return ["no livenessProbe"]
    return ["the livenessProbe reaches /health"] if any("/health" in _spelled(t) for t in _texts(probe)) else []


def _texts(node) -> list[str]:
    """Every string in a probe, and each list of strings joined (an exec command is one string to the shell)."""
    if isinstance(node, dict):
        return [t for v in node.values() for t in _texts(v)]
    if isinstance(node, list):
        parts = [t for v in node for t in _texts(v)]
        return parts + [" ".join(str(v) for v in node)]
    return [str(node)]


def _spelled(text: str) -> str:
    """The text as a server would route it: percent-decoded once, lower-cased, slashes and dot-segments collapsed."""
    text = unquote(text)
    # POSIX keeps a leading //; a server routes it as /. Collapse every run of slashes.
    return posixpath.normpath(re.sub(r"/+", "/", text.lower()))


def test_the_liveness_check_catches_health_by_any_probe():
    assert liveness_problems(None) == ["no livenessProbe"]
    assert liveness_problems({"tcpSocket": {"port": 8000}}) == []
    for probe in ({"httpGet": {"path": "/health", "port": 8000}},
                  {"httpGet": {"path": "/%68ealth", "port": 8000}},
                  {"httpGet": {"path": "/Health", "port": 8000}},
                  {"httpGet": {"path": "//x/../health", "port": 8000}},
                  {"httpGet": {"path": "//health", "port": 8000}},
                  {"exec": {"command": ["curl", "-f", "http://127.0.0.1:8000/health"]}}):  # fmt: skip
        assert liveness_problems(probe) == ["the livenessProbe reaches /health"], probe


def test_the_db_image_tag_starts_with_its_postgres_version(tmp_path, monkeypatch):
    """CloudNativePG reads the server version from the tag and refuses one that doesn't start with it."""
    tags = {}

    def fake_image_tag(image, prefix=""):
        tags[image] = f"{image}:{prefix}0123456789ab"
        return tags[image]

    monkeypatch.setattr(k8s, "image_tag", fake_image_tag)
    assert k8s.cmd_pin(argparse.Namespace(overlay=OVERLAY, out=tmp_path, app="")) == 0
    db = tags[k8s.DB_IMAGE]
    assert db.rpartition(":")[2].startswith(k8s.postgres_version() + "-"), db
    assert f"value: {json.dumps(db)}" in (tmp_path / "kustomization.yaml").read_text()


def test_the_operator_is_pinned_by_version_and_digest():
    assert k8s.CNPG_VERSION in k8s.CNPG_URL and len(k8s.CNPG_SHA256) == 64


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("atlas-realms:0123456789ab", ("newTag", "0123456789ab")),
        ("localhost:5000/atlas-realms:0123456789ab", ("newTag", "0123456789ab")),
        ("registry.example:5000/team/atlas-realms@sha256:" + "a" * 64, ("digest", "sha256:" + "a" * 64)),
    ],
)
def test_the_image_tag_is_after_the_last_colon_past_the_registry(ref, expected):
    assert k8s.image_ref(ref) == expected
    pinned = yaml.safe_load(k8s.pinned_kustomization(OVERLAY, k8s.PINNED, ref, "atlas-realms-db:x"))
    registry = {"newName": name} if (name := ref.split("@")[0].removesuffix(":0123456789ab")) != "atlas-realms" else {}
    assert pinned["images"] == [{"name": "atlas-realms", **registry, expected[0]: expected[1]}]


def test_a_published_app_image_is_pinned_without_building_one(tmp_path, monkeypatch):
    built = []
    monkeypatch.setattr(
        k8s, "image_tag", lambda image, prefix="": built.append(image) or f"{image}:{prefix}0123456789ab"
    )
    ref = "ghcr.io/smk762/argus-realms:0.3.0"
    assert k8s.cmd_pin(argparse.Namespace(overlay=OVERLAY, out=tmp_path, app=ref)) == 0
    assert built == [k8s.DB_IMAGE]
    assert (tmp_path / "images.txt").read_text().splitlines()[0] == ref  # what k3d imports and the smoke test runs
    pinned = yaml.safe_load((tmp_path / "kustomization.yaml").read_text())["images"]
    assert pinned == [{"name": "atlas-realms", "newName": "ghcr.io/smk762/argus-realms", "newTag": "0.3.0"}]


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("ghcr.io/smk762/argus-realms:0.3.0", "ghcr.io/smk762/argus-realms"),
        ("ghcr.io/smk762/argus-realms", "ghcr.io/smk762/argus-realms"),
        ("localhost:5000/argus-realms", "localhost:5000/argus-realms"),
        ("localhost:5000/argus-realms:build", "localhost:5000/argus-realms"),
        ("repo:tag@sha256:" + "a" * 64, "repo"),
        ("ghcr.io/smk762/argus-realms:0.3.0@sha256:" + "b" * 64, "ghcr.io/smk762/argus-realms"),
    ],
)
def test_image_name_strips_the_tag_or_digest_and_keeps_a_registry_port(ref, expected):
    assert k8s.image_name(ref) == expected


@pytest.mark.parametrize("ref", ["atlas-realms", "localhost:5000/atlas-realms"])
def test_an_image_without_a_tag_is_refused(ref):
    with pytest.raises(SystemExit, match="no tag"):
        k8s.image_ref(ref)


@pytest.mark.parametrize(("body", "expected"), [(b"<html>502 Bad Gateway</html>", "<html>502"), (b"", "")])
def test_a_non_json_error_body_still_returns_the_status(monkeypatch, body, expected):
    import io
    import urllib.error

    def refuse(url, timeout):
        raise urllib.error.HTTPError(url, 502, "Bad Gateway", {}, io.BytesIO(body))

    monkeypatch.setattr(k8s, "_OPENER", _Opener(refuse))
    status, data = k8s.http_json("http://127.0.0.1:1/health")
    assert status == 502 and data["raw"].startswith(expected)


@pytest.mark.parametrize(
    ("body", "expected"), [(b"<html>default backend</html>", {"raw": "<html>default backend</html>"}),
                           (b"", {"raw": ""}), (b"[1, 2]", {"raw": [1, 2]}), (b'{"ok": true}', {"ok": True})],
)  # fmt: skip
def test_any_success_body_returns_a_dict(monkeypatch, body, expected):
    import io

    class Answer(io.BytesIO):
        status = 200

    monkeypatch.setattr(k8s, "_OPENER", _Opener(lambda url, timeout: Answer(body)))
    assert k8s.http_json("http://127.0.0.1:1/health") == (200, expected)


def test_pin_writes_and_succeeds_outside_the_repo(monkeypatch, tmp_path, capsys):
    import argparse

    monkeypatch.setattr(k8s, "image_tag", lambda image, prefix="": f"{image}:{prefix}0123456789ab")
    monkeypatch.setattr(k8s, "postgres_version", lambda: "16.16")
    out = tmp_path / "pinned"
    assert k8s.cmd_pin(argparse.Namespace(out=out, overlay=OVERLAY, app="")) == 0
    pinned = yaml.safe_load((out / "kustomization.yaml").read_text())
    assert (out / pinned["resources"][0]).resolve() == OVERLAY.resolve()
    assert str(out) in capsys.readouterr().out


def test_a_failed_migration_fails_at_once_with_its_logs(monkeypatch):
    calls = []

    def fake(*args, **kw):
        calls.append(args)
        if "logs" in args:
            return "relation already exists\n"
        return '[{"type":"Failed","status":"True","reason":"BackoffLimitExceeded"}]'

    monkeypatch.setattr(k8s, "kubectl", fake)
    monkeypatch.setattr(k8s.time, "sleep", lambda s: pytest.fail("polled again after the job had failed"))
    with pytest.raises(SystemExit, match="(?s)BackoffLimitExceeded.*relation already exists"):
        k8s.wait_job("realms-migrate", 900)
    monkeypatch.setattr(k8s, "kubectl", lambda *a, **kw: '[{"type":"Complete","status":"True"}]')
    k8s.wait_job("realms-migrate", 900)


def test_a_probe_that_times_out_fails_cleanly_and_removes_its_pod(monkeypatch):
    deleted = []

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(k8s.subprocess, "run", slow)
    monkeypatch.setattr(k8s, "kubectl", lambda *a, **kw: deleted.append(a) or "")
    first = k8s.reach("np-probe-stranger", False, "atlas-realms:x")
    assert first.startswith("timed out")  # never "refused": a timeout is not a verdict
    k8s.reach("np-probe-stranger", False, "atlas-realms:x")
    pods = [a[a.index("pod") + 1] for a in deleted]
    assert all(a[:4] == ("-n", k8s.NAMESPACE, "delete", "pod") for a in deleted)
    assert len(pods) == 2 and pods[0] != pods[1]  # unique names: a leftover pod can't break the next run


def test_the_smoke_verdicts_survive_python_O(monkeypatch):
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(k8s))
    assert not [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Assert)]
    with pytest.raises(SystemExit, match="FAILED: ticks lost"):
        k8s.check(False, "ticks lost")


def test_no_worker_pod_is_a_clear_failure(monkeypatch):
    monkeypatch.setattr(k8s, "kubectl", lambda *a, **kw: "")
    with pytest.raises(SystemExit, match="no tick worker pod for region cook-strait"):
        k8s.worker_pods("cook-strait")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://127.0.0.1/health", "data:,{}"])
def test_http_json_opens_only_http_and_https(monkeypatch, url):
    opened = []
    monkeypatch.setattr(k8s, "_OPENER", _Opener(lambda *a, **k: opened.append(a)))
    with pytest.raises(ValueError, match="non-http"):
        k8s.http_json(url)
    assert not opened


class _Opener:
    def __init__(self, open_) -> None:  # noqa: ANN001
        self.open = open_


@pytest.mark.parametrize("scheme", ["file", "ftp", "data"])
def test_the_opener_has_no_handler_for_other_schemes(scheme):
    # http_json checks the URL it is given, but a redirect goes through the opener alone
    assert scheme not in k8s._OPENER.handle_open


def test_install_cnpg_fetches_only_over_https(monkeypatch):
    opened = []
    monkeypatch.setattr(k8s, "CNPG_URL", "file:///etc/hostname")
    monkeypatch.setattr(k8s.urllib.request, "urlopen", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(k8s, "_OPENER", _Opener(lambda *a, **k: opened.append(a)), raising=False)
    with pytest.raises(SystemExit, match="non-https"):
        k8s.install_cnpg()
    assert not opened


def _public_cidrs(policy: dict) -> list[str]:
    """The address blocks a policy's egress reaches. A rule with no `to` (or an empty one) allows every destination.

    Kubernetes restricts egress only when Egress is among the policy types. A policy that is not an egress policy
    leaves every destination open, so this reports the public blocks rather than an empty list.
    """
    if "Egress" not in policy_types(policy):
        return ["0.0.0.0/0", "::/0"]
    out = []
    for rule in policy.get("egress") or []:
        if not rule.get("to"):
            out += ["0.0.0.0/0", "::/0"]
        out += [peer["ipBlock"]["cidr"] for peer in rule.get("to") or [] if peer.get("ipBlock")]
    return out


@pytest.mark.parametrize("rule", [{}, {"to": []}, {"to": None}, {"ports": [{"port": 443}]}])
def test_an_egress_rule_without_a_destination_counts_as_public(rule):
    assert _public_cidrs({"egress": [rule]}) == ["0.0.0.0/0", "::/0"]
    in_cluster = {"to": [{"podSelector": {}}]}
    assert _public_cidrs({"egress": [in_cluster]}) == []
    assert _public_cidrs({"egress": [in_cluster, rule]}) == ["0.0.0.0/0", "::/0"]
    # No Egress type: Kubernetes leaves egress unrestricted, even when the spec has no egress rules.
    assert _public_cidrs({"policyTypes": ["Ingress"]}) == ["0.0.0.0/0", "::/0"]
    assert _public_cidrs({}) == ["0.0.0.0/0", "::/0"]


def _credential_sources(spec: dict) -> list[str]:
    """Every way a pod spec could be handed a password: the variable itself, anything from a Secret or a whole
    Secret or ConfigMap, a connection string with one in it, and a mounted Secret, in any container."""
    found = []
    for c in [*(spec.get("initContainers") or []), *spec["containers"]]:
        for item in c.get("env") or []:
            val = item.get("value") or ""
            in_url = re.search(r"://[^/@\s]*:[^/@\s]+@|\bpassword\s*=", val, re.I)
            literal_secret = bool(SECRETISH.search(item["name"]) and val and not item.get("valueFrom"))
            if (
                item["name"] == "PGPASSWORD"
                or "secretKeyRef" in (item.get("valueFrom") or {})
                or in_url
                or literal_secret
            ):
                found.append(f"{c['name']}: env {item['name']}")
        if c.get("envFrom"):
            found.append(f"{c['name']}: envFrom")
    for v in spec.get("volumes") or []:
        sources = (v.get("projected") or {}).get("sources") or []
        if "secret" in v or "csi" in v or any("secret" in s for s in sources):
            found.append(f"volume {v['name']}")
    return found


@pytest.mark.parametrize(
    "spec",
    [
        {"containers": [{"name": "c", "envFrom": [{"secretRef": {"name": "s"}}]}]},
        {"containers": [{"name": "c", "env": [{"name": "P", "valueFrom": {"secretKeyRef": {"name": "s"}}}]}]},
        {"containers": [{"name": "c"}, {"name": "d", "env": [{"name": "PGPASSWORD", "value": "x"}]}]},
        {"containers": [{"name": "c"}], "initContainers": [{"name": "i", "envFrom": [{"secretRef": {"name": "s"}}]}]},
        {"containers": [{"name": "c"}], "volumes": [{"name": "v", "secret": {"secretName": "s"}}]},
        {"containers": [{"name": "c", "env": [{"name": "DSN", "value": "postgresql://u:pw@db:5432/x"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "DSN", "value": "host=db user=u password=pw"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "DSN", "value": "postgresql://db/x?password=pw"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "POSTGRES_PASSWORD", "value": "hunter2"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "DB_PASSWORD", "value": "hunter2"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "REDIS_PASS", "value": "hunter2"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "API_SECRET", "value": "s3cr3t"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "AUTH_TOKEN", "value": "tok"}]}]},
        {"containers": [{"name": "c", "env": [{"name": "DB_PWD", "value": "pw"}]}]},
        {"containers": [{"name": "c"}], "volumes": [{"name": "v", "projected": {"sources": [{"secret": {}}]}}]},
    ],
)
def test_the_proxy_check_sees_every_way_to_pass_a_password(spec):
    assert _credential_sources(spec)


def test_tick_workers_reach_the_drand_relays_only_through_the_proxy():
    """Workers hold the database password, so they get no public route. The proxy has the route and no password."""
    policies = by_name(of("NetworkPolicy"))
    tick = policies["realms-tick-egress"]
    assert _public_cidrs(tick) == []
    proxy_peer = {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "realms-beacon-proxy"}}}
    assert any(proxy_peer in rule.get("to", []) for rule in tick["egress"])
    assert _public_cidrs(policies["realms-beacon-proxy-egress"]) == ["0.0.0.0/0"]
    proxy = dict(pod_specs())["realms-beacon-proxy"]
    assert _credential_sources(proxy["spec"]) == []
    assert "realms.dragonhound.dev/db-client" not in proxy["metadata"]["labels"]
    for name, tmpl in pod_specs():
        if not name.startswith("realms-tick-"):
            continue
        tick_env = {item["name"]: item.get("value") for item in tmpl["spec"]["containers"][0]["env"]}
        assert tick_env["HTTPS_PROXY"] == "http://realms-beacon-proxy:8112", name


def test_the_postgres_check_accepts_any_selector_that_selects_the_db_pods():
    policies = by_name(of("NetworkPolicy"))
    by_expr = copy.deepcopy(policies)
    by_expr["realms-db-ingress"]["podSelector"] = {
        "matchExpressions": [{"key": "cnpg.io/cluster", "operator": "In", "values": ["realms-db"]}]
    }
    assert db_ingress_problems(by_expr) == []
    other = copy.deepcopy(policies)
    other["realms-db-ingress"]["podSelector"] = {"matchLabels": {"cnpg.io/cluster": "other"}}
    assert "realms-db-ingress does not select the realms-db pods" in db_ingress_problems(other)


def test_every_database_client_verifies_the_servers_certificate():
    """sslmode=require encrypts without checking who answers: anyone in between could collect the password."""
    clients = 0
    for name, tmpl in pod_specs():
        spec = tmpl["spec"]
        for c in spec.get("initContainers", []) + spec["containers"]:
            env = {e["name"]: e.get("value") for e in c.get("env") or []}
            if "ATLAS_REALMS_DSN" not in env:
                continue
            clients += 1
            dsn = dict(part.split("=", 1) for part in env["ATLAS_REALMS_DSN"].split())
            assert dsn["sslmode"] == "verify-full", (name, c["name"])
            folder, _, file = dsn["sslrootcert"].rpartition("/")
            mount = next(m for m in c["volumeMounts"] if m["mountPath"] == folder)
            assert mount["readOnly"] is True and "subPath" not in mount  # a subPath would never see a renewed CA
            sources = next(v for v in spec["volumes"] if v["name"] == mount["name"])["projected"]["sources"]
            # Only the certificate: the Secret holds the CA's key too.
            assert sources == [{"secret": {"name": "realms-db-ca", "items": [{"key": "ca.crt", "path": file}]}}]
    assert clients == 2 + 2 * len(k8s.read_regions())  # the API, the migrate job, each worker and its init container


def _smoke_failure_text(exc: BaseException) -> str:
    """The operator-visible text of a smoke failure, including grouped or chained causes."""
    parts = [str(exc)]
    if isinstance(exc, BaseExceptionGroup):
        parts.extend(_smoke_failure_text(e) for e in exc.exceptions)
    if exc.__cause__ is not None:
        parts.append(_smoke_failure_text(exc.__cause__))
    elif exc.__context__ is not None and not exc.__suppress_context__:
        parts.append(_smoke_failure_text(exc.__context__))
    return "\n".join(parts)


def test_smoke_reports_the_netpol_probe_when_the_game_check_also_fails(monkeypatch):
    """cmd_smoke runs the game and the network-policy probe together. If the game check raises, the probe's
    failure must still be retrieved and reported: otherwise the operator only sees the game error, and the
    ~100 s probe's result is discarded."""
    monkeypatch.setattr(k8s, "kubectl", lambda *a, **k: "atlas-realms:smoke")

    def game(_a):
        raise SystemExit("FAILED: game check")

    def netpol(_image):
        raise SystemExit("FAILED: netpol probe")

    monkeypatch.setattr(k8s, "smoke_game", game)
    monkeypatch.setattr(k8s, "netpol_refuses_strangers", netpol)

    with pytest.raises(BaseException) as caught:
        k8s.cmd_smoke(argparse.Namespace(port=18110, overlay=k8s.OVERLAY))
    text = _smoke_failure_text(caught.value)
    assert "game check" in text
    assert "netpol probe" in text
