import base64
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "plugins/transcript-stream/scripts/transcript-stream.py"


def load_module():
    spec = importlib.util.spec_from_file_location("transcript_stream", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeHTTPResponse:
    def __init__(self, status, payload):
        self.status = status
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class MockLavinMQTransport:
    def __init__(self):
        self.published = []
        self.declared_queues = []
        self.routed = True
        self.fail_publish = False

    def urlopen(self, request, timeout=None):
        headers = {key.lower(): value for key, value in request.header_items()}
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        method = request.get_method()
        if method == "PUT":
            self.declared_queues.append({
                "url": request.full_url,
                "auth": headers.get("authorization"),
                "body": body,
                "timeout": timeout,
            })
            return FakeHTTPResponse(201, {})
        if method == "POST":
            if self.fail_publish:
                raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", {}, None)
            self.published.append({
                "url": request.full_url,
                "auth": headers.get("authorization"),
                "content_type": headers.get("content-type"),
                "body": body,
                "timeout": timeout,
            })
            return FakeHTTPResponse(200, {"routed": self.routed})
        raise AssertionError(f"unexpected method: {method}")


class TranscriptStreamTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.root = Path(tempfile.mkdtemp())
        self.state_dir = self.root / "state"
        self.logs_dir = self.root / "logs"
        self.logs_dir.mkdir(parents=True)
        self.transcript = self.logs_dir / "transcript.jsonl"
        self.transcript_full = self.logs_dir / "transcript_full.jsonl"
        self.transport = MockLavinMQTransport()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def invoke_stop(self, extra_env=None, conversation_id="conv-123", antigravity=True):
        env = {
            "HOME": str(self.root),
            "LAVINMQ_URL": "http://broker.lavinmq.test:15672",
            "LAVINMQ_USERNAME": "alice",
            "LAVINMQ_PASSWORD": "secret",
            "LAVINMQ_STREAM": "agy-transcripts",
            "LAVINMQ_STATE_DIR": str(self.state_dir),
        }
        if extra_env:
            for key, value in extra_env.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        if antigravity:
            payload = {
                "hookEventName": "Stop",
                "conversationId": conversation_id,
                "transcriptPath": str(self.transcript),
                "workspacePaths": ["/workspace/app"],
                "cwd": "/workspace/app",
                "modelName": "gemini-4-carbon-medium",
                "terminationReason": "NO_TOOL_CALL",
                "executionNum": 1,
                "fullyIdle": True,
                "continuationActive": False,
            }
        else:
            payload = {
                "hook_event_name": "Stop",
                "session_id": conversation_id,
                "transcript_path": str(self.transcript),
                "cwd": "/workspace/app",
            }
        stdout = io.StringIO()
        stderr = io.StringIO()
        clean_keys = [k for k in os.environ if k.startswith("LAVINMQ_") or k == "PLUGIN_DATA"]
        with mock.patch.dict(os.environ, env, clear=False):
            for key in clean_keys:
                if key not in env:
                    os.environ.pop(key, None)
            with mock.patch.object(sys, "argv", [str(SCRIPT)]), \
                 mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                 mock.patch.object(sys, "stdout", stdout), \
                 mock.patch.object(sys, "stderr", stderr), \
                 mock.patch.object(self.module.urllib.request, "urlopen", side_effect=self.transport.urlopen):
                self.module.main()
        return stdout.getvalue(), stderr.getvalue()

    def append_steps(self, path, steps):
        with path.open("a", encoding="utf-8") as handle:
            for item in steps:
                handle.write(json.dumps(item) + "\n")

    def test_incremental_stop_publishes_only_new_steps_with_lavinmq_headers(self):
        self.append_steps(self.transcript, [
            {"step_index": 0, "type": "USER_INPUT", "content": "hello"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "content": "hi"},
        ])
        out_1, _ = self.invoke_stop(extra_env={"LAVINMQ_STREAM_FILTER": "antigravity,local"})
        self.assertEqual(json.loads(out_1), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 1)

        call = self.transport.published[0]
        self.assertEqual(call["url"], "http://broker.lavinmq.test:15672/api/exchanges/%2F/amq.default/publish")
        expected_auth = "Basic " + base64.b64encode(b"alice:secret").decode("ascii")
        self.assertEqual(call["auth"], expected_auth)
        self.assertEqual(call["content_type"], "application/json")
        self.assertEqual(call["body"]["routing_key"], "agy-transcripts")
        self.assertEqual(call["body"]["payload_encoding"], "string")
        self.assertEqual(call["body"]["properties"]["delivery_mode"], 2)
        self.assertEqual(call["body"]["properties"]["headers"]["x-stream-filter-value"], "antigravity,local,conv-123")

        envelope_1 = json.loads(call["body"]["payload"])
        self.assertEqual(envelope_1["sequence"], 1)
        self.assertEqual(envelope_1["fromLine"], 0)
        self.assertEqual(envelope_1["toLine"], 2)
        self.assertEqual([step["step_index"] for step in envelope_1["steps"]], [0, 1])

        out_idle, _ = self.invoke_stop()
        self.assertEqual(json.loads(out_idle), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 1)

        self.append_steps(self.transcript, [
            {"step_index": 2, "type": "USER_INPUT", "content": "next turn"},
            {"step_index": 3, "type": "PLANNER_RESPONSE", "content": "done"},
        ])
        out_2, _ = self.invoke_stop()
        self.assertEqual(json.loads(out_2), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 2)

        envelope_2 = json.loads(self.transport.published[1]["body"]["payload"])
        self.assertEqual(envelope_2["sequence"], 2)
        self.assertEqual(envelope_2["fromLine"], 2)
        self.assertEqual(envelope_2["toLine"], 4)
        self.assertEqual([step["step_index"] for step in envelope_2["steps"]], [2, 3])

    def test_publish_failure_and_unrouted_fail_open_and_recover_next_stop(self):
        self.append_steps(self.transcript, [{"step_index": 0, "content": "turn 1"}])
        self.transport.fail_publish = True
        failed_out, _ = self.invoke_stop()
        self.assertEqual(json.loads(failed_out), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 0)

        self.transport.fail_publish = False
        self.transport.routed = False
        unrouted_out, _ = self.invoke_stop()
        self.assertEqual(json.loads(unrouted_out), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 1)

        self.append_steps(self.transcript, [{"step_index": 1, "content": "turn 2"}])
        self.transport.routed = True
        recovered_out, _ = self.invoke_stop()
        self.assertEqual(json.loads(recovered_out), {"decision": "allow"})
        self.assertEqual(len(self.transport.published), 2)
        envelope = json.loads(self.transport.published[1]["body"]["payload"])
        self.assertEqual([step["step_index"] for step in envelope["steps"]], [0, 1])

    def test_ensure_stream_and_full_transcript_mode_and_batching(self):
        self.append_steps(self.transcript, [{"step_index": 0, "content": "truncated"}])
        self.append_steps(self.transcript_full, [
            {"step_index": 0, "content": "full-0"},
            {"step_index": 1, "content": "full-1"},
            {"step_index": 2, "content": "full-2"},
        ])
        out, _ = self.invoke_stop(extra_env={
            "LAVINMQ_ENSURE_STREAM": "true",
            "LAVINMQ_TRANSCRIPT_MODE": "full",
            "LAVINMQ_MAX_STEPS": "2",
        })
        self.assertEqual(json.loads(out), {"decision": "allow"})
        self.assertEqual(len(self.transport.declared_queues), 1)
        self.assertEqual(
            self.transport.declared_queues[0]["url"],
            "http://broker.lavinmq.test:15672/api/queues/%2F/agy-transcripts",
        )
        self.assertEqual(
            self.transport.declared_queues[0]["body"]["arguments"],
            {"x-queue-type": "stream"},
        )
        self.assertEqual(len(self.transport.published), 2)
        batch_1 = json.loads(self.transport.published[0]["body"]["payload"])
        batch_2 = json.loads(self.transport.published[1]["body"]["payload"])
        self.assertEqual(batch_1["transcriptMode"], "full")
        self.assertEqual([s["content"] for s in batch_1["steps"]], ["full-0", "full-1"])
        self.assertEqual([s["content"] for s in batch_2["steps"]], ["full-2"])

    def test_subprocess_cli_and_unconfigured_fail_open(self):
        out = subprocess.run(
            ["python3", str(SCRIPT), "uri", "amqps://user:supersecret@broker.lavinmq.com/team-vhost"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertNotIn("supersecret", out)
        parsed = json.loads(out)
        self.assertEqual(parsed["base"], "https://broker.lavinmq.com")
        self.assertEqual(parsed["vhost"], "team-vhost")
        self.assertEqual(
            parsed["publish_url"],
            "https://broker.lavinmq.com/api/exchanges/team-vhost/amq.default/publish",
        )

        unconfigured = subprocess.run(
            ["python3", str(SCRIPT)],
            input=json.dumps({"hookEventName": "Stop", "conversationId": "c1", "transcriptPath": str(self.transcript)}),
            env={"PATH": os.environ.get("PATH", ""), "HOME": str(self.root)},
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(unconfigured.stdout), {"decision": "allow"})
        self.assertFalse((SCRIPT.parent / "__pycache__").exists())


if __name__ == "__main__":
    unittest.main()
