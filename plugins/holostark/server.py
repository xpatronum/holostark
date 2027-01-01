"""Read-only local MCP server. Uses only the Python standard library."""

import argparse
import http.client
import json
import re
import sys
from contextlib import closing
from urllib.parse import urlencode

HOST = "127.0.0.1"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
KEY = r"^[\w][\w.-]{0,79}$"
FIELDS = {
    "project": {
        "type": "string",
        "minLength": 1,
        "maxLength": 80,
        "description": "Exact project name or ID",
    },
    "run": {
        "type": "string",
        "minLength": 1,
        "maxLength": 80,
        "description": "HoloStark channel ID",
    },
    "agent": {
        "type": "string",
        "minLength": 1,
        "maxLength": 80,
        "description": "Exact agent name",
    },
    "titles": {
        "type": "boolean",
        "description": "Include public execution titles when requested. Default false.",
    },
}
TOOL = {
    "name": "live_status",
    "description": "Read HoloStark agents, question counts, token usage and Codex limits on this computer.",
    "inputSchema": {
        "type": "object",
        "properties": FIELDS,
        "additionalProperties": False,
    },
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
}


class Unavailable(Exception):
    pass


def get(port, path, token=None):
    # Direct loopback, no proxy environment, redirect following or token persistence.
    with closing(http.client.HTTPConnection(HOST, port, timeout=4)) as connection:
        connection.request(
            "GET", path, headers={"x-voice-token": token} if token else {}
        )
        response = connection.getresponse()
        if response.status == 404:
            raise Unavailable(
                "This console needs a native RethinkDB board with Live Status support."
            )
        if response.status != 200:
            raise Unavailable(f"HoloStark returned HTTP {response.status}.")
        data = response.read(262145)
        if len(data) > 262144:
            raise Unavailable("Unexpected HoloStark response size.")
        return data


def snapshot(port, args):
    base = f"http://{HOST}:{port}"
    page = get(port, "/")
    match = re.search(rb'<meta name="voice-token" content="([\w-]+)"', page)
    if not match:
        raise Unavailable("The local address did not return the HoloStark console.")
    path = "/api/workspace/live-status/summary"
    if args:
        path += "?" + urlencode(args)
    data = json.loads(get(port, path, match[1].decode("ascii")))
    if not isinstance(data, dict) or not isinstance(data.get("channels"), dict):
        if isinstance(data, dict) and data.get("error") == "ambiguous_project":
            raise Unavailable(
                "Multiple projects share this name. Select a channel ID or project ID."
            )
        if isinstance(data, dict) and "error" in data:
            raise Unavailable(
                "No match. Check the exact project, channel or agent name."
            )
        raise Unavailable("Unexpected HoloStark summary.")
    params = {}
    if args.keys() & {"project", "run", "agent"} and data["channel_count"] == 1:
        params["run"] = next(iter(data["channels"]))
    data["board_url"] = base + "/#board" + ("?" + urlencode(params) if params else "")
    inbox = base + "/#board?tab=questions"
    groups = data.get("question_groups", [])
    for group in groups:
        group["questions_url"] = inbox + "&" + urlencode({"run": group["run"]})
    if data["questions_waiting_for_user"]:
        # A partial list must never direct all pending questions to one channel.
        links = {g["questions_url"] for g in groups if g["waiting_for_user"]}
        shown = sum(g["waiting_for_user"] for g in groups)
        if len(links) == 1 and shown == data["questions_waiting_for_user"]:
            data["questions_url"] = next(iter(links))
        else:
            data["questions_url"] = inbox + ("&" + urlencode(params) if params else "")
    return data


def valid(args):
    if not isinstance(args, dict) or args.keys() - FIELDS.keys():
        return False
    for name, value in args.items():
        if name == "titles":
            if not isinstance(value, bool):
                return False
        elif (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 80
            or name != "project"
            and not re.fullmatch(KEY, value)
        ):
            return False
    return True


def call(port, args):
    try:
        text = json.dumps(
            snapshot(port, args),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        return {"content": [{"type": "text", "text": text}]}
    except Unavailable as exc:
        error = str(exc)
    except (OSError, http.client.HTTPException):
        error = "Cannot reach HoloStark. Check the running console and port."
    except (KeyError, ValueError, TypeError, RecursionError, StopIteration):
        error = "Unexpected HoloStark response."
    return {
        "isError": True,
        "content": [{"type": "text", "text": f"http://{HOST}:{port}/#board — {error}"}],
    }


def handle(message, port):
    if (
        not isinstance(message, dict)
        or message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
    ):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid request"},
        }
    if "id" not in message:
        return None
    reply = {"jsonrpc": "2.0", "id": message["id"]}
    method = message["method"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        reply["error"] = {"code": -32602, "message": "Invalid parameters"}
    elif method == "initialize":
        version = params.get("protocolVersion")
        reply["result"] = {
            "protocolVersion": version if version in PROTOCOLS else PROTOCOLS[0],
            "serverInfo": {"name": "holostark", "version": "0.1.0"},
            "capabilities": {"tools": {}},
        }
    elif method == "ping":
        reply["result"] = {}
    elif method == "tools/list":
        reply["result"] = {"tools": [TOOL]}
    elif method == "tools/call":
        args = params.get("arguments", {})
        if params.get("name") != TOOL["name"] or not valid(args):
            reply["error"] = {
                "code": -32602,
                "message": "Unknown tool or invalid filters",
            }
        else:
            reply["result"] = call(port, args)
    elif method == "resources/list":
        reply["result"] = {"resources": []}
    elif method == "resources/templates/list":
        reply["result"] = {"resourceTemplates": []}
    else:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    return reply


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8097)
    port = parser.parse_args().port
    if not 1 <= port <= 65535:
        parser.error("Expected a console port between 1 and 65535")
    for line in sys.stdin.buffer:
        try:
            reply = handle(json.loads(line), port)
        except (ValueError, RecursionError):
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Invalid JSON"},
            }
        if reply is not None:
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
