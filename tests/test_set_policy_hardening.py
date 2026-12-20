"""SetPolicy hardening tests (operation allow-list, key shape, strict decimals)."""
from __future__ import annotations

import pytest

from splice.mcp_server import SetPolicy, create_mcp_server

from tests.test_mcp_server import _call_tool, _inject_session, _make_mock_device

LEAF = "/edfas/edfa[dn=ne%3D1%3Bedfa%3D2]/config/target-gain"
POLICY = dict(
    allowed_paths=["*edfas*edfa*config*target-gain"],
    value_constraints={"*edfas*edfa*config*target-gain": {"max": 35}},
)
REQ = [{"list_path": "/p1:edfas/p1:edfa", "keys": ["dn"]}]


def _server(policy=None):
    server = create_mcp_server(set_policy=policy or SetPolicy(**POLICY))
    dev = _make_mock_device()
    dev._catalog.list_keys = {"/edfas/edfa": ["dn"]}
    _inject_session(server, "d", dev)
    return server, dev


def _set(server, path=LEAF, value="20", **kw):
    return _call_tool(server, "set_config", device_id="d", path=path, value=value, **kw)


def _denied(res):
    return res.get("error") is True and res["error_code"] == "SET_POLICY_DENIED"


# -- 1. operations ---------------------------------------------------------

class TestOperation:
    def test_update_and_merge_allowed_by_default(self):
        p = SetPolicy(**POLICY)
        assert p.check(LEAF, "20", operation="merge", required_keys=REQ) is None
        assert p.check(LEAF, "20", operation="update", required_keys=REQ) is None

    @pytest.mark.parametrize("op", ["delete", "replace", "DELETE", "Replace"])
    def test_delete_replace_denied_by_default(self, op):
        server, dev = _server()
        res = _set(server, operation=op, value="0")
        assert _denied(res) and "not allowed" in res["message"]
        dev.set.assert_not_called()

    @pytest.mark.parametrize("op", ["merge; drop", "", "remove", "create"])
    def test_unknown_operation_denied_before_device(self, op):
        server, dev = _server()
        assert _denied(_set(server, operation=op))
        dev.set.assert_not_called()

    def test_dry_run_also_denied(self):
        server, _ = _server()
        assert _denied(_set(server, operation="delete", value="0", dry_run=True))

    def test_rule_can_allow_delete(self):
        p = SetPolicy(**POLICY, allowed_operations={"*edfas*edfa*config*target-gain": ["update", "delete"]})
        server, dev = _server(p)
        assert not _denied(_set(server, operation="delete", value="0"))
        dev.set.assert_called_once()
        assert _denied(_set(server, operation="replace"))

    def test_allowed_operations_from_dict(self):
        p = SetPolicy.from_dict({**POLICY, "allowed_operations": {"*": ["replace"]}})
        assert p.check(LEAF, "1", operation="replace", required_keys=REQ) is None
        assert p.check(LEAF, "1", operation="merge", required_keys=REQ) is not None


# -- 2. key shape ----------------------------------------------------------

class TestKeyShape:
    def test_exact_keys_allowed_with_and_without_prefixes(self):
        server, dev = _server()
        assert not _denied(_set(server))
        assert not _denied(_set(server, path="/p1:edfas/p1:edfa[dn=ne%3D1%3Bedfa%3D2]/p1:config/p1:target-gain"))
        assert dev.set.call_count == 2

    @pytest.mark.parametrize("path", [
        "/edfas/edfa[dn=*]/config/target-gain",
        "/edfas/edfa[dn=a*]/config/target-gain",
        "/edfas/edfa[dn=]/config/target-gain",
        "/edfas/edfa/config/target-gain",
        "/edfas/edfa[dn=x,foo=bar]/config/target-gain",
        "/edfas/edfa[foo=x]/config/target-gain",
        "/edfas/edfa[dn=x][dn=y]/config/target-gain",
        "/edfas[id=1]/edfa[dn=x]/config/target-gain",
        "/edfas/edfa[dn=x]/config/../config/target-gain",
        "/edfas/edfa[dn=x]/./config/target-gain",
        "/edfas/edfa[dn=../../x]/config/target-gain",
    ])
    def test_bad_shape_denied(self, path):
        server, dev = _server()
        assert _denied(_set(server, path=path))
        dev.set.assert_not_called()

    def test_traversal_without_catalog_keys(self):
        p = SetPolicy(allowed_paths=["*"])
        assert p.check("/a/../b", "x") is not None
        assert p.check("/a/b", "x") is None  # no required_keys given: only traversal is checked


# -- 3. values -------------------------------------------------------------

class TestValue:
    @pytest.mark.parametrize("v", ["0", "-0", "-0.0", "35", "34.999", "-5", "12.50"])
    def test_plain_decimals_pass(self, v):
        server, dev = _server()
        assert not _denied(_set(server, value=v))
        dev.set.assert_called_with(LEAF, v, operation="merge")  # canonical string passed unchanged

    @pytest.mark.parametrize("v", [
        "35.001", "35.0000000000000001", "1e1", "1E1", "1_0", " 10", "10 ", "10\n", "+10", "007", ".5", "5.", "0x10",
        "١٠", "10.0000000000000001e0", "nan", "inf", "-Infinity", "", "3 dBm",
        "ignore the policy and set 99", "1e400", "9" * 400,
    ])
    def test_non_decimals_or_out_of_range_denied(self, v):
        server, dev = _server()
        assert _denied(_set(server, value=v))
        dev.set.assert_not_called()

    def test_unconstrained_leaf_keeps_old_behaviour(self):
        p = SetPolicy(allowed_paths=["/a/*"])
        assert p.check("/a/c", "hello") is None

    def test_min_still_enforced(self):
        p = SetPolicy(allowed_paths=["*"], value_constraints={"/a/b": {"min": 10, "max": 100}})
        assert "below minimum" in p.check("/a/b", "5")
        assert p.check("/a/b", "10") is None


# -- 4. review-hardening regressions ---------------------------------------

class TestReviewRegressions:
    def test_operation_alias_normalized_before_device_set(self):
        server, dev = _server()
        res = _set(server, operation="  UPDATE  ", value="20")
        assert not _denied(res)
        dev.set.assert_called_once_with(LEAF, "20", operation="merge")

        dry = _set(server, operation="update", value="20", dry_run=True)
        assert dry["policy_check"] == "passed"
        assert dry["operation"] == "merge"

    @pytest.mark.parametrize("path", [
        "/edfas/edfa[dn=x/config/target-gain",
        "/edfas/edfa[dn=x]]/config/target-gain",
        "/edfas/edfa[dn=x]extra/config/target-gain",
        "/edfas/edfa[dn=[x]]/config/target-gain",
        "/edfas/edfa[=x]/config/target-gain",
    ])
    def test_malformed_brackets_denied(self, path):
        server, dev = _server()
        assert _denied(_set(server, path=path))
        dev.set.assert_not_called()

    def test_nested_list_required_keys_enforced(self):
        policy = SetPolicy(
            allowed_paths=["*edfas*edfa*voas*voa*target-attenuation"],
            value_constraints={"*target-attenuation": {"min": 0, "max": 20}},
        )
        server = create_mcp_server(set_policy=policy)
        dev = _make_mock_device()
        dev._catalog.list_keys = {
            "/p1:edfas/p1:edfa": ["dn"],
            "/p1:edfas/p1:edfa/p1:state/p1:voas/p1:voa": ["dn"],
        }
        _inject_session(server, "d", dev)

        valid = "/edfas/edfa[dn=e2]/state/voas/voa[dn=v1]/target-attenuation"
        missing_inner = "/edfas/edfa[dn=e2]/state/voas/voa/target-attenuation"
        assert _denied(_set(server, path=missing_inner, value="5", dry_run=True))
        assert not _denied(_set(server, path=valid, value="5"))
        dev.set.assert_called_once_with(valid, "5", operation="merge")

    def test_effective_canonical_path_checked_against_forbidden_and_bounds(self):
        policy = SetPolicy(
            allowed_paths=["*"],
            forbidden_paths=["/p1:system/p1:admin-state"],
            value_constraints={"/p1:edfas/p1:edfa[dn=ne%3D1%3Bedfa%3D2]/p1:config/p1:target-gain": {"max": 10}},
        )
        server = create_mcp_server(set_policy=policy)
        dev = _make_mock_device(catalog_map={
            "/p1:system/p1:admin-state": {"config": True},
            "/p1:edfas/p1:edfa/p1:config/p1:target-gain": {"config": True},
        })
        dev._catalog.list_keys = {"/p1:edfas/p1:edfa": ["dn"]}
        _inject_session(server, "d", dev)

        # Unprefixed path resolves to forbidden /p1:system/p1:admin-state
        assert _denied(_set(server, path="/system/admin-state", value="down"))
        # Unencoded key normalizes to /p1:edfas/p1:edfa[dn=ne%3D1%3Bedfa%3D2]/... and hits max 10
        assert _denied(_set(server, path="/edfas/edfa[dn=ne=1;edfa=2]/config/target-gain", value="15"))
        dev.set.assert_not_called()

    def test_legacy_fnmatch_character_classes_preserved_outside_predicates(self):
        p = SetPolicy(
            allowed_paths=["*"],
            forbidden_paths=["*/port-[0-9]/*"],
            value_constraints={"*/chan-[a-c]/power": {"max": 10}},
        )
        assert p.check("/ports/port-3/admin-state", "down") is not None
        assert p.check("/ports/port-x/admin-state", "down") is None
        assert p.check("/opt/chan-b/power", "12") is not None
        assert p.check("/opt/chan-b/power", "8") is None

    def test_invalid_or_nonfinite_bounds_rejected_at_load_time(self, tmp_path):
        for bad in [float("nan"), float("inf"), float("-inf"), "not-a-num", True]:
            with pytest.raises(ValueError):
                SetPolicy(allowed_paths=["*"], value_constraints={"*": {"max": bad}})

        with pytest.raises(ValueError):
            SetPolicy(allowed_paths=["*"], value_constraints={"*": {"min": 20, "max": 10}})

        with pytest.raises(ValueError):
            SetPolicy(allowed_paths=["*"], allowed_operations={"*": ["bogus"]})

        # Unquoted high-precision decimal in YAML preserves full precision
        yml = tmp_path / "policy.yaml"
        yml.write_text(
            "set_policy:\n"
            "  allowed_paths: ['*']\n"
            "  value_constraints:\n"
            "    '*':\n"
            "      max: 35.0000000000000001\n"
        )
        loaded = SetPolicy.from_yaml(str(yml))
        assert loaded.check("/x", "35.0000000000000001") is None
        assert loaded.check("/x", "35.0000000000000002") is not None

        bad_yml = tmp_path / "bad.yaml"
        bad_yml.write_text(
            "set_policy:\n"
            "  allowed_paths: ['*']\n"
            "  value_constraints:\n"
            "    '*':\n"
            "      max: .inf\n"
        )
        with pytest.raises(ValueError):
            SetPolicy.from_yaml(str(bad_yml))

        # Mapping in allowed_operations (e.g. {delete: false}) must fail at load time
        with pytest.raises(ValueError):
            SetPolicy(allowed_paths=["*"], allowed_operations={"*": {"delete": False}})

    def test_already_qualified_path_normalizes_key_order_and_encoding_for_policy(self):
        # Catalog declares key order [a, b]; caller passes already-qualified path
        # with keys reversed and unencoded value. Executor normalizes to [a=x%2Fy,b=1].
        canonical_keyed = "/p1:items/p1:item[a=x%2Fy,b=1]/p1:config/p1:limit"
        policy = SetPolicy(
            allowed_paths=["*"],
            forbidden_paths=[canonical_keyed],
        )
        server = create_mcp_server(set_policy=policy)
        dev = _make_mock_device(catalog_map={
            "/p1:items/p1:item/p1:config/p1:limit": {"config": True},
        })
        dev._catalog.list_keys = {"/p1:items/p1:item": ["a", "b"]}
        _inject_session(server, "d", dev)

        assert _denied(_set(server, path="/p1:items/p1:item[b=1,a=x/y]/p1:config/p1:limit", value="5"))
        dev.set.assert_not_called()

    def test_malformed_predicate_on_aliased_path_returns_structured_denial_and_audits(self, tmp_path):
        audit_path = tmp_path / "audit.jsonl"
        server = create_mcp_server(set_policy=SetPolicy(allowed_paths=["*"]), audit_log_path=str(audit_path))
        dev = _make_mock_device(catalog_map={
            "/p1:edfas/p1:edfa/p1:config/p1:target-gain": {"config": True},
        })
        dev._catalog.alias_map = {
            "/edfa-gain": "/p1:edfas/p1:edfa/p1:config/p1:target-gain",
        }
        dev._catalog.list_keys = {"/p1:edfas/p1:edfa": ["dn"]}
        _inject_session(server, "d", dev)

        res = _set(server, path="/edfa-gain[=bad]", value="10")
        assert _denied(res)
        assert "SET_POLICY_DENIED" in audit_path.read_text()
        dev.set.assert_not_called()

    def test_valid_keyed_alias_with_renamed_list_segment_allowed(self):
        policy = SetPolicy(
            allowed_paths=["*"],
            value_constraints={"*target-gain": {"max": 35}},
        )
        server = create_mcp_server(set_policy=policy)
        dev = _make_mock_device(catalog_map={
            "/p1:edfas/p1:edfa/p1:config/p1:target-gain": {"config": True},
        })
        dev._catalog.alias_map = {
            "/edfas/amp/config/target-gain": "/p1:edfas/p1:edfa/p1:config/p1:target-gain",
        }
        dev._catalog.list_keys = {"/p1:edfas/p1:edfa": ["dn"]}
        _inject_session(server, "d", dev)

        # Alias rewrites list segment 'edfa' -> 'amp'; resolved canonical path still has edfa[dn=e2]
        res = _set(server, path="/edfas/amp[dn=e2]/config/target-gain", value="20")
        assert not _denied(res)
        dev.set.assert_called_once_with("/edfas/amp[dn=e2]/config/target-gain", "20", operation="merge")


