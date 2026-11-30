#!/usr/bin/env python3
import base64
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True


def truthy(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def state_directory():
    override = os.environ.get("LAVINMQ_STATE_DIR") or os.environ.get("PLUGIN_DATA")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local/state")
    return base / "agent-hooks/transcript-stream"


def resolve_config(raw_url=None):
    url_text = (raw_url if raw_url is not None else os.environ.get("LAVINMQ_URL", "")).strip()
    if not url_text:
        return None
    parsed = urllib.parse.urlsplit(url_text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https", "amqp", "amqps"):
        raise ValueError(f"unsupported LAVINMQ_URL scheme: {parsed.scheme or 'empty'}")
    host = parsed.hostname
    if not host:
        raise ValueError("LAVINMQ_URL is missing hostname")
    host_literal = f"[{host}]" if ":" in host else host
    port = parsed.port
    if scheme == "amqp":
        http_scheme = "http"
        http_port = 15672 if port in (None, 5672) else port
        base_path = ""
        url_vhost = urllib.parse.unquote(parsed.path.lstrip("/")) if parsed.path not in ("", "/") else "/"
    elif scheme == "amqps":
        http_scheme = "https"
        http_port = None if port in (None, 5671, 443) else port
        base_path = ""
        url_vhost = urllib.parse.unquote(parsed.path.lstrip("/")) if parsed.path not in ("", "/") else "/"
    else:
        http_scheme = scheme
        http_port = port
        base_path = parsed.path.rstrip("/")
        url_vhost = "/"
    netloc = f"{host_literal}:{http_port}" if http_port else host_literal
    base = f"{http_scheme}://{netloc}{base_path}"
    vhost = os.environ.get("LAVINMQ_VHOST") or url_vhost or "/"
    exchange = os.environ.get("LAVINMQ_EXCHANGE") or "amq.default"
    stream = os.environ.get("LAVINMQ_STREAM") or "antigravity-transcripts"
    routing_key = os.environ.get("LAVINMQ_ROUTING_KEY") or stream
    username = os.environ.get("LAVINMQ_USERNAME")
    if username is None:
        username = urllib.parse.unquote(parsed.username) if parsed.username is not None else "guest"
    password = os.environ.get("LAVINMQ_PASSWORD")
    if password is None:
        password = urllib.parse.unquote(parsed.password) if parsed.password is not None else "guest"
    vhost_enc = urllib.parse.quote(vhost, safe="")
    exchange_enc = urllib.parse.quote(exchange, safe="")
    stream_enc = urllib.parse.quote(stream, safe="")
    timeout = float(os.environ.get("LAVINMQ_TIMEOUT") or "5")
    max_steps = int(os.environ.get("LAVINMQ_MAX_STEPS") or "0")
    mode = (os.environ.get("LAVINMQ_TRANSCRIPT_MODE") or "compact").strip().lower()
    if mode not in ("compact", "full"):
        mode = "compact"
    return {
        "base": base,
        "vhost": vhost,
        "exchange": exchange,
        "stream": stream,
        "routing_key": routing_key,
        "username": username,
        "password": password,
        "timeout": timeout,
        "max_steps": max(0, max_steps),
        "mode": mode,
        "ensure_stream": truthy(os.environ.get("LAVINMQ_ENSURE_STREAM")),
        "stream_filter": (os.environ.get("LAVINMQ_STREAM_FILTER") or "").strip().strip(","),
        "publish_url": f"{base}/api/exchanges/{vhost_enc}/{exchange_enc}/publish",
        "queue_url": f"{base}/api/queues/{vhost_enc}/{stream_enc}",
    }


def http_json(method, url, body, username, password, timeout):
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", errors="replace").strip()
        return response.status, (json.loads(raw) if raw else {})


def ensure_stream_queue(config):
    body = {"durable": True, "auto_delete": False, "arguments": {"x-queue-type": "stream"}}
    status, _ = http_json("PUT", config["queue_url"], body, config["username"], config["password"], config["timeout"])
    return 200 <= status < 300


def select_transcript_path(raw_path, mode):
    if not raw_path:
        return None, mode
    target = Path(raw_path).expanduser()
    if mode == "full":
        candidate = target.with_name("transcript_full.jsonl")
        if candidate.is_file():
            return candidate, "full"
    return (target if target.is_file() else None), "compact"


def read_complete_lines(path):
    content = path.read_text(encoding="utf-8", errors="replace")
    return [line[:-1].rstrip("\r") for line in content.splitlines(keepends=True) if line.endswith("\n")]


def parse_step(line):
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {"value": value}
    except ValueError:
        return {"raw": line}


def cursor_paths(directory, harness, conversation_id, transcript_path):
    digest = hashlib.sha256(f"{harness}\0{conversation_id}\0{transcript_path}".encode("utf-8")).hexdigest()[:32]
    return directory / f"{digest}.json", directory / f"{digest}.lock"


def load_cursor(path):
    if not path.is_file():
        return {"nextLine": 0, "lastStepIndex": -1, "sequence": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "nextLine": int(data.get("nextLine", 0)),
            "lastStepIndex": int(data.get("lastStepIndex", -1)),
            "sequence": int(data.get("sequence", 0)),
        }
    except (ValueError, OSError, TypeError):
        return {"nextLine": 0, "lastStepIndex": -1, "sequence": 0}


def save_cursor(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def build_filter_value(extra, conversation_id):
    return f"{extra},{conversation_id}" if extra else conversation_id


def publish_envelope(config, envelope):
    filter_value = build_filter_value(config["stream_filter"], envelope["conversationId"])
    body = {
        "properties": {
            "content_type": "application/json",
            "delivery_mode": 2,
            "headers": {
                "x-stream-filter-value": filter_value,
                "conversation_id": envelope["conversationId"],
                "harness": envelope["harness"],
                "sequence": envelope["sequence"],
            },
        },
        "routing_key": config["routing_key"],
        "payload": json.dumps(envelope, separators=(",", ":"), ensure_ascii=False),
        "payload_encoding": "string",
    }
    status, result = http_json(
        "POST", config["publish_url"], body, config["username"], config["password"], config["timeout"],
    )
    return 200 <= status < 300 and bool(result.get("routed"))


def chunked(items, size):
    if size <= 0 or len(items) <= size:
        return [items]
    return [items[index:index + size] for index in range(0, len(items), size)]


def process_stop(payload, antigravity):
    config = resolve_config()
    if not config:
        return
    harness = "antigravity" if antigravity else ("claude-or-codex")
    conversation_id = str(payload.get("conversationId") or payload.get("session_id") or "").strip()
    raw_transcript = payload.get("transcriptPath") or payload.get("transcript_path") or ""
    transcript_file, effective_mode = select_transcript_path(raw_transcript, config["mode"])
    if not conversation_id or transcript_file is None:
        return
    resolved_path = str(transcript_file.resolve())
    directory = state_directory()
    directory.mkdir(parents=True, exist_ok=True)
    state_file, lock_file = cursor_paths(directory, harness, conversation_id, resolved_path)
    with lock_file.open("w", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        lines = read_complete_lines(transcript_file)
        cursor = load_cursor(state_file)
        next_line = cursor["nextLine"] if len(lines) >= cursor["nextLine"] else 0
        pending = lines[next_line:]
        if not pending:
            return
        sequence = cursor["sequence"]
        last_step_index = cursor["lastStepIndex"]
        if config["ensure_stream"] and sequence == 0:
            ensure_stream_queue(config)
        for batch in chunked(pending, config["max_steps"]):
            steps = [parse_step(item) for item in batch]
            from_line = next_line
            to_line = next_line + len(steps)
            next_sequence = sequence + 1
            for step in steps:
                if isinstance(step.get("step_index"), int):
                    last_step_index = max(last_step_index, step["step_index"])
            envelope = {
                "schema": "agent-hooks.lavinmq-transcript-delta.v1",
                "harness": harness,
                "conversationId": conversation_id,
                "sequence": next_sequence,
                "fromLine": from_line,
                "toLine": to_line,
                "stepCount": len(steps),
                "transcriptMode": effective_mode,
                "transcriptPath": resolved_path,
                "workspacePaths": payload.get("workspacePaths") or ([payload["cwd"]] if payload.get("cwd") else []),
                "cwd": payload.get("cwd") or "",
                "modelName": payload.get("modelName") or payload.get("model") or "",
                "terminationReason": payload.get("terminationReason") or "",
                "executionNum": payload.get("executionNum", 0),
                "fullyIdle": bool(payload.get("fullyIdle", True)),
                "continuationActive": bool(payload.get("continuationActive") or payload.get("stop_hook_active")),
                "capturedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "steps": steps,
            }
            routed = publish_envelope(config, envelope)
            if not routed and config["ensure_stream"] and config["exchange"] == "amq.default":
                if ensure_stream_queue(config):
                    routed = publish_envelope(config, envelope)
            if not routed:
                raise RuntimeError(f"LavinMQ did not route message to {config['routing_key']}")
            next_line = to_line
            sequence = next_sequence
            save_cursor(state_file, {
                "conversationId": conversation_id,
                "transcriptPath": resolved_path,
                "nextLine": next_line,
                "lastStepIndex": last_step_index,
                "sequence": sequence,
                "updatedAt": envelope["capturedAt"],
            })


def cli(argv):
    command = argv[0]
    if command == "uri":
        raw = argv[1] if len(argv) > 1 else None
        config = resolve_config(raw)
        if not config:
            raise ValueError("LAVINMQ_URL is not set")
        public = {
            key: config[key]
            for key in ("base", "vhost", "exchange", "stream", "routing_key", "mode", "publish_url", "queue_url")
        }
        print(json.dumps(public))
        return 0
    if command == "status":
        config = resolve_config()
        directory = state_directory()
        tracked = len(list(directory.glob("*.json"))) if directory.is_dir() else 0
        info = {
            "configured": bool(config),
            "stateDir": str(directory),
            "trackedConversations": tracked,
        }
        if config:
            info["publishUrl"] = config["publish_url"]
            info["stream"] = config["stream"]
            info["routingKey"] = config["routing_key"]
            info["mode"] = config["mode"]
        print(json.dumps(info))
        return 0
    raise ValueError(f"unknown subcommand: {command}")


def main():
    if len(sys.argv) > 1:
        sys.exit(cli(sys.argv[1:]))
    raw = sys.stdin.read()
    antigravity = '"hookEventName"' in raw
    try:
        payload = json.loads(raw) if raw.strip() else {}
        event = payload.get("hookEventName") if antigravity else payload.get("hook_event_name")
        if event == "Stop":
            process_stop(payload, antigravity)
    except Exception as error:
        if truthy(os.environ.get("LAVINMQ_DEBUG")):
            sys.stderr.write(f"transcript-stream: {error}\n")
    if antigravity:
        print('{"decision":"allow"}')


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.stderr.write(f"transcript-stream: {error}\n")
        sys.exit(1)
