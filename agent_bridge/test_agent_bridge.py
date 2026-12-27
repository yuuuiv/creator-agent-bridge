"""Regression tests. Run with python -B -m unittest discover -s agent_bridge -v."""

import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

if __package__:
    from . import agent_bridge as bridge
else:
    import agent_bridge as bridge

HERE = Path(__file__).resolve().parent


def fixtures():
    return json.loads((HERE / "fixtures" / "fixtures.json").read_text(encoding="utf-8"))


def facts(decisions):
    return {d["object_id"]: d["evidence"][0]["fact"] for d in decisions}


class PreviewTests(unittest.TestCase):
    def test_missing_stats_do_not_free_a_reserved_mailbox(self):
        data = fixtures()
        data["requests"] = [r for r in data["requests"] if r["id"] == "b1"]
        creator = next(c for c in data["creators"] if c["creatorId"] == "c01")
        del creator["avgViews"]
        rows, errors = bridge.process(data)
        self.assertEqual(errors, [{"object_id": "c01", "error": "missing_field"}])
        observed = facts(rows)
        self.assertEqual(observed["b1/p1/2/c01"], "duplicate/retry_pending")
        self.assertEqual(observed["b1/p1/3/c02"], "duplicate/duplicate_email")
        self.assertEqual(observed["b1/p1/6/c04"], "planned/awaiting_confirmation")
        self.assertNotIn("@", str((rows, errors)))

    def test_pending_retry_blocks_new_preview_and_shared_mailbox(self):
        data = fixtures()
        snapshot = deepcopy(data)
        rows, _ = bridge.process(data)
        observed = facts(rows)
        self.assertEqual(observed["r04/p1/c01"], "failed/drain_budget_exceeded")
        self.assertEqual(observed["b1/p1/2/c01"], "duplicate/retry_pending")
        self.assertEqual(observed["b1/p1/3/c02"], "duplicate/duplicate_email")
        self.assertEqual(data, snapshot)

    def test_deduplicate_before_applying_cap(self):
        ids = [f"x{i}" for i in range(201)]
        contacts = {k: k + "@example.test" for k in ids}
        contacts["alias"] = " X0@EXAMPLE.TEST "
        project = {"expired": False, "contacts": contacts}
        batch = ["unknown", "x0", "x0", "alias", *ids[1:], "x200"]
        rows = bridge.plan_invite_batch(batch, project)
        self.assertEqual([r["creatorId"] for r in rows], batch)
        self.assertEqual(
            [r["reason"] for r in rows[:4]],
            ["no_email", "awaiting_confirmation", "duplicate_in_request", "duplicate_email"],
        )
        self.assertEqual(sum(r["status"] == "planned" for r in rows), 200)
        self.assertEqual(rows[-3]["status"], "planned")
        self.assertEqual(rows[-2]["reason"], "batch_limit_exceeded")
        self.assertEqual(rows[-1]["reason"], "duplicate_in_request")
        self.assertNotIn("@", json.dumps(rows))

    def test_input_limit_checked_before_deduplication(self):
        project = {"expired": False, "contacts": {"a": "a@example.test"}}
        self.assertEqual(len(bridge.plan_invite_batch(["a"] * 1000, project)), 1000)
        with self.assertRaises(ValueError):
            bridge.plan_invite_batch(["a"] * 1001, project)

    def test_only_server_can_resolve_addresses(self):
        with self.assertRaises(ValueError):
            bridge.plan_invite_batch([{"creatorId": "c1", "email": "x@example.test"}], {})
        data = fixtures()
        data["projects"]["p1"]["contacts"]["c03"] = "hidden@example.test"
        rows = bridge.FixtureTools(data).call_tool(bridge.PLAN, {"creatorIds": ["c03"], "projectId": "p1"})
        self.assertEqual(rows[0]["reason"], "no_email")

    def test_expired_and_existing(self):
        project = {"expired": True, "contacts": {}, "existing": {"a": "sent", "b": "queued"}}
        self.assertEqual(bridge.plan_invite_batch(["a"], project)[0]["reason"], "project_expired")
        project["expired"] = False
        planned = bridge.plan_invite_batch(["a", "b"], project)
        self.assertEqual([r["reason"] for r in planned], ["already_sent", "already_queued"])

    def test_bad_mailboxes_do_not_stop_neighbours(self):
        values = [None, 1, "", "x", "x..x@example.test", "x@bad.test.", "x@ex.test"]
        contacts = {str(k): v for k, v in enumerate(values)}
        rows = bridge.plan_invite_batch(list(contacts), {"expired": False, "contacts": contacts})
        self.assertEqual([r["reason"] for r in rows], ["no_email"] * 6 + ["awaiting_confirmation"])

    def test_existing_task_without_email_does_not_reserve_a_new_slot(self):
        project = {
            "expired": False,
            "existing": {"a": "queued", "b": "sent"},
            "contacts": {"a": None, "b": "bad", "d": "d@example.test"},
        }
        rows = bridge.plan_invite_batch(["a", "b", "c", "d"], project)
        self.assertEqual(
            [r["reason"] for r in rows],
            ["already_queued", "already_sent", "no_email", "awaiting_confirmation"],
        )

    def test_pending_holds_only_its_own_project_and_does_not_use_capacity(self):
        data = fixtures()
        data["projects"]["other"] = deepcopy(data["projects"]["p1"])
        tools = bridge.FixtureTools(data)
        same = tools.call_tool(bridge.PLAN, {"creatorIds": ["c02", "c01"], "projectId": "p1"})
        other = tools.call_tool(bridge.PLAN, {"creatorIds": ["c01"], "projectId": "other"})
        self.assertEqual(same[0]["reason"], "duplicate_email")
        self.assertEqual(other[0]["status"], "planned")
        contacts = {f"x{i}": f"x{i}@example.test" for i in range(201)}
        rows = bridge.plan_invite_batch(
            list(contacts), {"expired": False, "contacts": contacts, "existing": {"x0": "retry_pending"}}
        )
        self.assertEqual(sum(r["status"] == "planned" for r in rows), 200)


class ScreeningTests(unittest.TestCase):
    def screen(self, criteria):
        results = bridge.filter_creators(fixtures()["creators"], criteria)
        return [r["creatorId"] for r in results]

    def test_defaults_stable_ties_and_true_only(self):
        self.assertEqual(self.screen({}), ["c06", "c01", "c02", "c05", "c04"])
        for flag in [False, 1, "true", None]:
            candidate = dict(fixtures()["creators"][0], hasContact=flag)
            self.assertEqual(bridge.filter_creators([candidate], {}), [])

    def test_direct_keyword_filter_skips_invalid_names(self):
        original = fixtures()["creators"][0]
        rows = [dict(original, name=name) for name in (None, 1, ["Mia"])] + [original]
        result = bridge.filter_creators(rows, {"mode": "keyword", "aiQuery": "mia"})
        self.assertEqual(result, [original])

    def test_missing_category_is_not_the_string_none(self):
        candidate = dict(fixtures()["creators"][0], skinTone=None)
        self.assertEqual(bridge.filter_creators([candidate], {"skinTone": "none"}), [])

    def test_closed_ranges_and_categories(self):
        self.assertEqual(
            self.screen(
                {
                    "followerMin": 48000,
                    "followerMax": 48000,
                    "avgViewsMin": 9000,
                    "avgViewsMax": 12000,
                    "language": "en",
                    "skinTone": "medium",
                    "region": "US",
                    "gender": "female",
                }
            ),
            ["c01"],
        )
        self.assertEqual(self.screen({"platform": "Instagram"}), ["c07"])
        self.assertEqual(self.screen({"avgViewsMax": 6500}), ["c04"])
        self.assertEqual(self.screen({"avgViewsMin": 16001}), [])
        self.assertEqual(self.screen({"language": "fr"}), [])

    def test_keyword_casefold_and_nonempty(self):
        self.assertEqual(self.screen({"mode": "keyword", "aiQuery": "  miA "}), ["c01", "c04"])
        for bad in [
            {"mode": "keyword"},
            {"mode": "keyword", "aiQuery": " "},
            {"aiQuery": "A"},
            {"followerMin": 5, "followerMax": 4},
            {"avgViewsMin": -1},
            {"avgViewsMax": True},
        ]:
            with self.subTest(criteria=bad), self.assertRaises(ValueError):
                self.screen(bad)


class ContractTests(unittest.TestCase):
    def test_https_adapter_uses_fixed_url_timeout_and_validated_params(self):
        post = Mock(return_value=(200, None, '["c01"]'))
        call = bridge.make_https_call_tool(base_url="https://gateway.test/v1/", post_json=post)
        rows, logs = bridge.process({"requests": fixtures()["requests"][:1]}, call)
        self.assertEqual(logs, [])
        self.assertIn("c01", facts(rows)["s1"])
        post.assert_called_once_with(
            "https://gateway.test/v1/tools",
            {"tool_name": bridge.SCREEN, "params": fixtures()["requests"][0]["params"]},
            timeout_ms=10000,
        )
        post.reset_mock()
        with self.assertRaises(bridge.Forbidden):
            call(bridge.PLAN, {"projectId": "p1", "creatorIds": ["c01"], "body": "send"})
        with self.assertRaises(ValueError):
            bridge.make_https_call_tool(base_url="http://gateway.test", post_json=post)
        post.assert_not_called()

    def test_https_adapter_does_not_echo_upstream_errors(self):
        post = Mock(side_effect=[(429, 18, "private_text"), (403, None, "private_text")])
        call = bridge.make_https_call_tool(base_url="https://gateway.test", post_json=post)
        rows, logs = bridge.process({"requests": fixtures()["requests"][:2]}, call)
        self.assertEqual([r["category"] for r in rows], [bridge.LIMIT, bridge.DENY])
        self.assertEqual(logs[0]["retry_after_s"], 18)
        self.assertEqual(logs[1]["status"], 403)
        self.assertNotIn("private_text", str((rows, logs)))

    def test_keyword_missing_query_and_blank_are_distinct(self):
        stub = Mock(return_value=["c01"])
        requests = [
            {"id": "absent", "tool": bridge.SCREEN, "params": {"mode": "keyword"}},
            {"id": "blank", "tool": bridge.SCREEN, "params": {"mode": "keyword", "aiQuery": " "}},
            {"id": "ok", "tool": bridge.SCREEN, "params": {}},
        ]
        rows, errors = bridge.process({"requests": requests}, stub)
        self.assertEqual([e["error"] for e in errors], ["missing_field", "invalid_data"])
        self.assertIn("c01", facts(rows)["ok"])
        stub.assert_called_once_with(bridge.SCREEN, {})

    def test_integer_valued_json_numbers_match_the_contract(self):
        data = fixtures()
        data["requests"] = [r for r in data["requests"] if r["id"] in ("s1", "d1")]
        data["inviteResults"] = []
        expected, _ = bridge.process(data)
        for request in data["requests"]:
            p = request["params"]
            if request["tool"] == bridge.SCREEN:
                p["followerMin"] = float(p["followerMin"])
            else:
                for item in p["negotiationItems"]:
                    item["amountMinor"] = float(item["amountMinor"])
        self.assertEqual(bridge.process(data), (expected, []))
        for bad in (True, -1.0, 1.5):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                bridge.validate(bridge.SCREEN, {"followerMin": bad})
            with self.subTest(value=bad), self.assertRaises(ValueError):
                bridge.validate(bridge.DRAFT, {"threadId": "t", "negotiationItems": [{"amountMinor": bad}]})

    def test_forbidden_fields_never_reach_transport(self):
        send = Mock()
        for tool, params in [
            (bridge.PLAN, {"creatorIds": ["c01"], "projectId": "p1", "email": "override@example.test"}),
            (bridge.PLAN, {"creatorIds": ["c01"], "projectId": "p1", "send": True}),
            (bridge.PLAN, {"creatorIds": ["c01"], "projectId": "p1", "body": "send"}),
            (bridge.SCREEN, {"balance": 999}),
            (bridge.SCREEN, {"hasContact": False}),
            (
                bridge.DRAFT,
                {"threadId": "t1", "negotiationItems": [{"amountMinor": 7}], "threadVersion": 4},
            ),
            (
                bridge.DRAFT,
                {"threadId": "t1", "negotiationItems": [{"amountMinor": 7}], "idempotencyKey": "custom"},
            ),
            (bridge.DRAFT, {"threadId": "t1", "negotiationItems": [{"amountMinor": 7, "accept": True}]}),
            ("send_invites", {}),
        ]:
            with self.subTest(tool=tool):
                results, logs = bridge.process(
                    {"requests": [{"id": "q", "tool": tool, "params": params}]}, send
                )
                self.assertEqual(results[0]["category"], bridge.DENY)
                self.assertEqual(logs[0]["error"], "forbidden_parameter")
                self.assertNotIn("override", json.dumps([results, logs]))
        send.assert_not_called()

    def test_alignment_without_mutation(self):
        items, target = [{"amountMinor": 123}], ["post"]
        before = deepcopy((items, target))
        self.assertTrue(bridge.check_negotiation_items(items, target))
        self.assertFalse(bridge.check_negotiation_items([], target))
        self.assertFalse(bridge.check_negotiation_items(items, "x"))
        self.assertEqual((items, target), before)
        results, _ = bridge.process(fixtures())
        index = {r["object_id"]: r["category"] for r in results}
        self.assertEqual(index["d1/t1"], bridge.HUMAN)
        self.assertEqual(index["d2/t2"], bridge.NEED)

    def test_injected_transport_and_sanitized_errors(self):
        stub = Mock(side_effect=[bridge.GatewayError(429, 9), ["c99"]])
        rows, errors = bridge.process({"requests": fixtures()["requests"][:2]}, stub)
        self.assertEqual(stub.call_count, 2)
        self.assertEqual(rows[0]["category"], bridge.LIMIT)
        self.assertEqual(errors[0]["retry_after_s"], 9)
        self.assertIn("c99", facts(rows)["s2"])
        self.assertNotIn("c01", facts(rows)["s2"])

    def test_bad_retry_after_is_not_echoed(self):
        stub = Mock(side_effect=bridge.GatewayError(429, "private_text"))
        rows, errors = bridge.process({"requests": fixtures()["requests"][:1]}, stub)
        self.assertNotIn("private_text", str([rows, errors]))
        self.assertNotIn("retry_after_s", errors[0])

    def test_cannot_forge_queued_via_preview(self):
        request = fixtures()["requests"][2]
        fake = [{"creatorId": c, "status": "queued"} for c in request["params"]["creatorIds"]]
        rows, errors = bridge.process({"requests": [request]}, Mock(return_value=fake))
        self.assertEqual(errors[0]["error"], "invalid_data")
        self.assertNotIn("queued", bridge.report(rows))

    def test_malformed_plan_row_isolated(self):
        data = fixtures()
        request = data["requests"][2]
        fake = bridge.FixtureTools(data).call_tool(bridge.PLAN, request["params"])
        del fake[1]["reason"]
        rows, errors = bridge.process({"requests": [request]}, Mock(return_value=fake))
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["object_id"], "b1/p1/2/c01")
        self.assertEqual(facts(rows)["b1/p1/6/c04"], "planned/awaiting_confirmation")

    def test_overlong_batch_rejected_before_transport(self):
        data = fixtures()
        request = data["requests"][2]
        request["params"]["creatorIds"] = ["same"] * 1001
        stub = Mock()
        _, errors = bridge.process({"requests": [request]}, stub)
        self.assertEqual(errors[0]["error"], "invalid_data")
        stub.assert_not_called()


class WorkflowTests(unittest.TestCase):
    def test_isolated_failures_and_categories(self):
        rows, logs = bridge.process(fixtures())
        by_ref = {r["object_id"]: r["category"] for r in rows}
        self.assertEqual(
            [r["error"] for r in logs], ["rate_limited", "auth", "auth", "invalid_json", "missing_field"]
        )
        self.assertEqual([r["status"] for r in logs[:3]], [429, 401, 403])
        self.assertEqual(by_ref["err-owner"], bridge.DENY)
        self.assertEqual(by_ref["err-login"], bridge.DENY)
        self.assertEqual(by_ref["err-limit"], bridge.LIMIT)
        self.assertEqual(by_ref["r05/p0/c04"], bridge.HUMAN)
        self.assertEqual(
            set(by_ref.values()), {bridge.GO, bridge.NEED, bridge.HUMAN, bridge.DENY, bridge.LIMIT}
        )

    def test_no_delivery_claim_and_retry_ownership(self):
        rows, logs = bridge.process(fixtures())
        output = bridge.report(rows)
        self.assertNotIn("已发送", output)
        self.assertNotIn("已送达", output)
        self.assertNotIn("@", output + str(logs))
        for line in output.splitlines():
            if "drain_budget_exceeded" in line:
                self.assertIn("需重试", line)
                self.assertIn("投递服务", line)
        self.assertIn("仅入队", output)
        self.assertIn("skipped/no_email", output)
        self.assertIn("duplicate/duplicate_email", output)

    def test_bad_records_never_hide_valid_siblings_or_leak_raw_text(self):
        data = fixtures()
        data["inviteResults"][:0] = [
            {"rowId": "x", "creatorId": "c1", "projectId": "p1", "status": "skipped"},
            {"rowId": "y", "creatorId": "c1", "projectId": "p1", "status": "failed", "reason": "untrusted"},
            {"rowId": "untrusted|bad", "status": "queued"},
        ]
        data["creators"].insert(0, {"creatorId": "c99"})
        data["mockResponses"]["err-owner"]["body"] = "untrusted"
        data["mockResponses"]["err-json"]["body"] = "{untrusted"
        rows, logs = bridge.process(data)
        self.assertNotIn("untrusted", str([rows, logs]))
        self.assertEqual(facts(rows)["y/p1/c1"], "unknown_state")
        self.assertEqual(facts(rows)["r01/p1/c06"], "queued")
        self.assertEqual(len(logs), 8)

    def test_broken_file_does_not_mask_valid_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "a.json").write_text("{", encoding="utf-8")
            (path / "b.json").write_text(json.dumps(fixtures()), encoding="utf-8")
            rows, logs = bridge.read_fixtures(path)
            self.assertEqual(logs[0]["error"], "invalid_json")
            self.assertIn("file-2/r04/p1/c01", facts(rows))

    def test_two_runs_are_byte_identical_and_match_published_examples(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            for run in ("one", "two"):
                subprocess.run(
                    [sys.executable, "-B", str(HERE / "agent_bridge.py"), "--out-dir", str(path / run)],
                    check=True,
                    capture_output=True,
                )
            for name in ("report.md", "errors.log"):
                first = (path / "one" / name).read_bytes()
                self.assertEqual(first, (path / "two" / name).read_bytes())
                self.assertEqual(first, (HERE / name).read_bytes().replace(b"\r\n", b"\n"))
                self.assertEqual((HERE / name).read_bytes(), (HERE.parent / name).read_bytes())


if __name__ == "__main__":
    unittest.main()
