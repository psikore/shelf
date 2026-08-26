"""
producer.py -- what an implementor actually writes.

The rule is unchanged by protobuf: gather your data, turn it into row messages,
yield them. The XML file, the threads, the flushing, the wire format and the
replay path are somebody else's problem, bound once in serve().

Run:  python producer.py     (starts a grpc.aio server, connects, renders)
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

import grpc

import capture_pb2 as pb
import capture_pb2_grpc as pb_grpc
from consumer import ListSink, consume, read_xml, record, recording, serve, table, xml_capture

# ---------------------------------------------------------------------------
# 1. The row. pb.Process from capture.proto is the source of truth for the UI
#    columns and the XML schema at once: `pid` and `name` carry [(ui) = true],
#    the other nine fields are captured but not rendered. Add a field to the
#    .proto and the capture picks it up with no code change here.
# ---------------------------------------------------------------------------


def process_from_json(obj: dict[str, Any]) -> pb.Process:
    """The only place the wire shape of the JSON is allowed to matter."""
    return pb.Process(
        pid=int(obj["pid"]),
        name=obj["image"],
        description=obj.get("desc", ""),
        cpu=float(obj["cpu_pct"]),
        memory=int(obj["working_set"]),
        exe=obj.get("exe_path", ""),
        cmdline=obj.get("cmdline", ""),
        user=obj.get("user", ""),
        parent_pid=int(obj.get("ppid", 0)),
        threads=int(obj.get("threads", 0)),
        elevated=bool(obj.get("elevated", False)),
    )


# ---------------------------------------------------------------------------
# 2. The fake collection. Stands in for whatever you really do: an agent over
#    a socket, a WMI query, psutil, a REST page loop. Paged and awaited so the
#    pipeline is genuinely streaming rather than list-then-emit.
# ---------------------------------------------------------------------------

_PAGES = [
    """[{"pid": 4, "image": "System", "desc": "NT Kernel & System",
         "cpu_pct": 0.4, "working_set": 1441792, "exe_path": "",
         "cmdline": "", "user": "NT AUTHORITY\\\\SYSTEM", "ppid": 0,
         "threads": 174, "elevated": true},
        {"pid": 1204, "image": "explorer.exe", "desc": "Windows Explorer",
         "cpu_pct": 1.8, "working_set": 178257920,
         "exe_path": "C:\\\\Windows\\\\explorer.exe", "cmdline": "explorer.exe",
         "user": "WORKSTATION\\\\alice", "ppid": 980, "threads": 92,
         "elevated": false}]""",
    """[{"pid": 6608, "image": "chrome.exe", "desc": "Google Chrome",
         "cpu_pct": 12.5, "working_set": 1073741824,
         "exe_path": "C:\\\\Program Files\\\\Google\\\\Chrome\\\\chrome.exe",
         "cmdline": "chrome.exe --type=renderer --lang=en-US",
         "user": "WORKSTATION\\\\alice", "ppid": 1204, "threads": 41,
         "elevated": false},
        {"pid": 9012, "image": "python.exe", "desc": "Python",
         "cpu_pct": 0.0, "working_set": 41943040,
         "exe_path": "C:\\\\Python313\\\\python.exe",
         "cmdline": "python.exe producer.py", "user": "WORKSTATION\\\\alice",
         "ppid": 6608, "threads": 8, "elevated": false}]""",
    """[{"pid": 9333, "image": "lsass.exe", "desc": "Local Security Authority",
         "cpu_pct": 0.1, "working_set": 14680064,
         "exe_path": "C:\\\\Windows\\\\System32\\\\lsass.exe",
         "cmdline": "lsass.exe", "user": "NT AUTHORITY\\\\SYSTEM", "ppid": 720,
         "threads": 11, "elevated": true}]""",
]


async def fetch_page(n: int) -> list[dict[str, Any]]:
    await asyncio.sleep(0.05)  # a real round trip
    return json.loads(_PAGES[n])


# ---------------------------------------------------------------------------
# 3. The run function. This is the part that should be boring to write.
#
#    `table()` supplies the open/close events and the Any packing, so the body
#    is just "make row messages". Nothing here knows about gRPC or XML.
# ---------------------------------------------------------------------------


async def scan_processes() -> AsyncIterator[pb.Process]:
    for n in range(len(_PAGES)):
        for obj in await fetch_page(n):
            yield process_from_json(obj)


async def run(request: pb.CaptureRequest) -> AsyncIterator[pb.Event]:
    async for ev in table("processes", pb.Process, scan_processes()):
        yield ev

    # The table renders whatever [(ui) = true] in capture.proto says; the
    # capture gets all eleven fields either way. To vary it per table -- a wide
    # view here, a narrow one somewhere else -- pass columns explicitly and the
    # .proto stays untouched:
    #
    #   table("processes", pb.Process, scan_processes(),
    #         columns=("pid", "name", "user", "cpu"))
    #
    # More tables go here, one after another; each lands in the same XML
    # document as its own <table> element, and on the same gRPC stream:
    #
    #   async for ev in table("modules", pb.Module, scan_modules()):
    #       yield ev


# If you would rather see the events, the long-hand form of the above is what
# you would expect -- `table()` is a convenience, not a framework:
#
#   async def run(request):
#       yield pb.Event(table_start=pb.TableStartEvent(
#           name="processes", row_type=pb.Process.DESCRIPTOR.full_name))
#       n = 0
#       async for p in scan_processes():
#           ev = pb.Event(); ev.table_row.row.Pack(p); yield ev; n += 1
#       yield pb.Event(table_close=pb.TableCloseEvent(name="processes", rows=n))


# ---------------------------------------------------------------------------
# 4. The call site: the one place that decides where the data goes.
# ---------------------------------------------------------------------------

WIDTHS = (8, 16)  # purely cosmetic; consume() guesses without it


def capture_for(request: pb.CaptureRequest):
    """Per-RPC policy. `request` is in hand, so the path can depend on the
    caller, or you can return no_capture() for clients you do not archive."""
    return xml_capture(f"{request.target or 'processes'}.xml")


async def main() -> None:
    path = "processes.xml"

    server, port = await serve(run, capture_for)
    print(f"grpc.aio server on 127.0.0.1:{port}")

    print("\nlive stream (XML written server-side, nobody in run() mentions it):")
    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        stub = pb_grpc.CaptureStub(channel)
        call = stub.Stream(pb.CaptureRequest(target="processes"))
        rows = await consume(call, widths=WIDTHS)  # the call IS an async iterator
        print(f"\n  streamed {rows} rows to the client and to {path}")

    print(f"\n{path}:")
    with open(path) as fh:
        print("".join("  " + line for line in fh))

    print("replay from disk through the same renderer:")
    await consume(read_xml(path), widths=WIDTHS)

    print("\ntest-style capture, no server and no files:")
    with recording(ListSink()) as captured:
        async for _ in record(run(pb.CaptureRequest())):
            pass
    rows = sum(e.WhichOneof("kind") == "table_row" for e in captured.events)
    print(f"  {len(captured.events)} events, {rows} rows")

    await server.stop(grace=None)


if __name__ == "__main__":
    asyncio.run(main())
