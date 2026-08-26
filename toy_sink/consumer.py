"""
consumer.py -- protobuf events, sinks, the grpc.aio servicer, and the renderer.

Everything here is infrastructure. A producer imports `table()` and its own row
message; it never mentions gRPC, files, threads or XML.

    producer: async generator of capture.Event
        |
        +--> record() --+--> ambient Sink (XmlSink -> processes.xml)   [server]
                        |
                        +--> yielded from the servicer --> the wire --> consume()

Two things change versus the dataclass version, and only two:

  * the schema walk is `msg.DESCRIPTOR.fields` instead of `dataclasses.fields`,
    and column visibility is the custom `(capture.ui)` field option;
  * the tee lives inside the servicer's async generator, so the capture is
    written on the server, per RPC, while the events go out over the wire.

Needs: lxml, grpcio, protobuf.  Generate the stubs first:
    python -m grpc_tools.protoc -I. --python_out=. --pyi_out=. \
           --grpc_python_out=. capture.proto
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, AsyncIterator, Callable, Iterable, Protocol, Sequence, runtime_checkable

import grpc
from google.protobuf import descriptor_pool, message_factory
from google.protobuf.descriptor import Descriptor, FieldDescriptor
from google.protobuf.message import Message
from lxml import etree

import capture_pb2 as pb
import capture_pb2_grpc as pb_grpc

# ---------------------------------------------------------------------------
# 1. Row schemas. The descriptor pool is the registry -- every generated module
#    you import registers itself, so a table name in an XML file is enough to
#    get the class back. Nothing to maintain.
# ---------------------------------------------------------------------------


@lru_cache(maxsize=None)
def row_class(full_name: str) -> type[Message]:
    """"capture.Process" -> the Process class."""
    desc = descriptor_pool.Default().FindMessageTypeByName(full_name)
    return message_factory.GetMessageClass(desc)  # protobuf >= 4.22


@lru_cache(maxsize=None)
def ui_columns(desc: Descriptor) -> tuple[str, ...]:
    """The subset a table renders, from the (capture.ui) field option.

    A message with no annotations renders every field, so you only start
    marking fields once the message grows wider than its table."""
    visible = tuple(f.name for f in desc.fields if f.GetOptions().Extensions[pb.ui])
    return visible or tuple(f.name for f in desc.fields)


def unpack_row(any_pb) -> Message:
    """Any -> the concrete row message. The type URL carries the name."""
    row = row_class(any_pb.TypeName())()
    any_pb.Unpack(row)
    return row


# ---------------------------------------------------------------------------
# 2. The producer-facing helper. `table()` brackets a stream of rows with the
#    open/close events. This is why a run() function stays three lines long.
# ---------------------------------------------------------------------------


def _start(name: str, desc: Descriptor, columns: Sequence[str]) -> pb.Event:
    return pb.Event(
        table_start=pb.TableStartEvent(
            name=name, row_type=desc.full_name, columns=columns
        )
    )


def _row(row: Message) -> pb.Event:
    ev = pb.Event()
    ev.table_row.row.Pack(row)  # in-place: no copy of the packed bytes
    return ev


def _close(name: str, rows: int) -> pb.Event:
    return pb.Event(table_close=pb.TableCloseEvent(name=name, rows=rows))


async def table(
    name: str,
    row_type: type[Message],
    rows: AsyncIterator[Message],
    *,
    columns: Sequence[str] = (),
) -> AsyncIterator[pb.Event]:
    """`columns` narrows or reorders this one table's UI view; leave it off and
    the row type's own (ui) options decide. Either way the capture gets every
    field."""
    yield _start(name, row_type.DESCRIPTOR, columns)
    n = 0
    try:
        async for row in rows:
            yield _row(row)
            n += 1
    except GeneratorExit:
        # The client hung up mid-table. Yielding now would raise; the sink
        # closes the dangling <table> in its __aexit__ instead.
        raise
    except BaseException:
        yield _close(name, n)  # the scan failed: close the table, then blow up
        raise
    else:
        yield _close(name, n)


# ---------------------------------------------------------------------------
# 3. Sinks. One method. Async, because the interesting ones touch a disk.
# ---------------------------------------------------------------------------


@runtime_checkable
class Sink(Protocol):
    async def emit(self, ev: pb.Event) -> None: ...


class NullSink:
    """The default. Nothing configured -> nothing written, no branches."""

    async def emit(self, ev: pb.Event) -> None:
        pass


class ListSink:
    """Handy in tests: assert on events instead of on files."""

    def __init__(self) -> None:
        self.events: list[pb.Event] = []

    async def emit(self, ev: pb.Event) -> None:
        self.events.append(ev)


class FanOutSink:
    """Two files, or a file plus a test capture."""

    def __init__(self, *sinks: Sink) -> None:
        self._sinks = sinks

    async def emit(self, ev: pb.Event) -> None:
        for s in self._sinks:
            await s.emit(ev)


class XmlSink:
    """Streams XML incrementally. Memory stays flat over a million rows and the
    file is well-formed at every flush point.

    All lxml calls are marshalled onto one dedicated thread, so the blocking
    write never runs on the event loop and never competes with the gRPC core's
    own threads for the writer.
    """

    def __init__(self, path: str, *, root: str = "capture") -> None:
        self.path = path
        self._root = root
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xml-sink")
        self._xf = self._writer = self._doc = self._table = None

    async def __aenter__(self) -> XmlSink:
        await self._on_writer_thread(self._open)
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            await asyncio.shield(self._on_writer_thread(self._close, exc))
        finally:
            self._pool.shutdown(wait=True)

    async def emit(self, ev: pb.Event) -> None:
        await self._on_writer_thread(self._write, ev)

    def _on_writer_thread(self, fn, *args):
        return asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    # -- everything below runs on the writer thread, one call at a time ------

    def _open(self) -> None:
        self._xf = etree.xmlfile(self.path, encoding="utf-8")
        self._writer = self._xf.__enter__()
        self._writer.write_declaration()
        self._doc = self._writer.element(self._root, version="1")
        self._doc.__enter__()

    def _write(self, ev: pb.Event) -> None:
        match ev.WhichOneof("kind"):
            case "table_start":
                start = ev.table_start
                self._table = self._writer.element(
                    "table", name=start.name, row_type=start.row_type
                )
                self._table.__enter__()
                self._writer.write(_columns_element(row_class(start.row_type)))
            case "table_row":
                self._writer.write(_row_element(unpack_row(ev.table_row.row)))
            case "table_close":
                self._table.__exit__(None, None, None)
                self._table = None
                self._writer.flush()

    def _close(self, exc) -> None:
        if self._table is not None:  # producer blew up or client hung up
            self._table.__exit__(*exc)
            self._table = None
        self._doc.__exit__(*exc)
        self._xf.__exit__(*exc)


class BufferedSink:
    """Drop-in wrapper so a slow disk cannot stall the gRPC stream: emit()
    returns as soon as the event is queued. Bounded, so a writer that falls
    behind back-pressures the producer instead of growing without limit."""

    def __init__(self, inner: Sink, maxsize: int = 1000) -> None:
        self._inner = inner
        self._q: asyncio.Queue = asyncio.Queue(maxsize)
        self._task: asyncio.Task | None = None

    async def __aenter__(self) -> BufferedSink:
        self._task = asyncio.create_task(self._drain(), name="buffered-sink")
        return self

    async def __aexit__(self, *exc) -> None:
        # The queued rows must reach the writer *before* the XmlSink below us
        # closes the document, so this drain has to finish even when we are
        # being cancelled -- which is the normal case: the client hung up.
        finish = asyncio.ensure_future(self._finish())
        try:
            await asyncio.shield(finish)
        except asyncio.CancelledError:
            await finish  # already cancelled; still let the flush complete
            raise

    async def _finish(self) -> None:
        await self._q.put(None)
        await self._task  # a write that failed surfaces here

    async def emit(self, ev: pb.Event) -> None:
        if self._task.done():  # writer died; re-raise instead of queueing
            await self._task
        await self._q.put(ev)

    async def _drain(self) -> None:
        while (ev := await self._q.get()) is not None:
            await self._inner.emit(ev)


# ---------------------------------------------------------------------------
# 4. Schema-derived XML. Add a field to a message and it appears in the file.
#    No per-field code anywhere. This is the descriptor walk that replaced
#    dataclasses.fields().
# ---------------------------------------------------------------------------

_TYPE_NAMES = {
    getattr(FieldDescriptor, n): n[len("TYPE_") :].lower()
    for n in dir(FieldDescriptor)
    if n.startswith("TYPE_")
}

_COERCE = {
    FieldDescriptor.CPPTYPE_INT32: int,
    FieldDescriptor.CPPTYPE_INT64: int,
    FieldDescriptor.CPPTYPE_UINT32: int,
    FieldDescriptor.CPPTYPE_UINT64: int,
    FieldDescriptor.CPPTYPE_DOUBLE: float,
    FieldDescriptor.CPPTYPE_FLOAT: float,
    FieldDescriptor.CPPTYPE_BOOL: lambda s: s == "True",
    FieldDescriptor.CPPTYPE_ENUM: int,
    FieldDescriptor.CPPTYPE_STRING: str,
}


def _columns_element(rt: type[Message]) -> etree._Element:
    """Every field, always -- the capture is the archive, not the view. The
    `ui` attribute is a hint for viewers that cannot import the descriptors."""
    el = etree.Element("columns")
    visible = set(ui_columns(rt.DESCRIPTOR))
    for f in rt.DESCRIPTOR.fields:
        col = etree.SubElement(el, "column", name=f.name, type=_TYPE_NAMES[f.type])
        if f.name not in visible:
            col.set("ui", "0")
    return el


def _row_element(row: Message) -> etree._Element:
    el = etree.Element("row")
    for f in row.DESCRIPTOR.fields:
        el.set(f.name, str(getattr(row, f.name)))
    return el


async def read_xml(path: str) -> AsyncIterator[pb.Event]:
    """The same events, back off disk: offline viewing and UI tests with no
    live target. iterparse keeps memory flat; row types come from the pool."""
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag != "table":
            continue
        rt = row_class(el.get("row_type"))
        coerce = {f.name: _COERCE[f.cpp_type] for f in rt.DESCRIPTOR.fields}
        yield _start(el.get("name"), rt.DESCRIPTOR, ())
        n = 0
        for row in el.iterfind("row"):
            yield _row(rt(**{k: coerce[k](v) for k, v in row.attrib.items()}))
            n += 1
        yield _close(el.get("name"), n)
        el.clear()


# ---------------------------------------------------------------------------
# 5. The ambient recorder. Bind a sink once, in the servicer; producers never
#    mention it. Nothing bound -> NullSink -> no disk IO.
#
#    grpc.aio runs each RPC handler in its own task, and a ContextVar set
#    inside that task is invisible to the others -- so two concurrent clients
#    get two captures with no bleed and no lock.
# ---------------------------------------------------------------------------


_recorder: ContextVar[Sink] = ContextVar("recorder", default=NullSink())


@contextmanager
def recording(sink: Sink):
    """For in-process pipelines and tests. Do not wrap an async generator's
    body in this: when the generator is closed from another task -- which is
    exactly what grpc.aio does on client cancellation -- the token belongs to
    a context that is no longer current and reset() raises. The servicer hands
    `record()` its sink explicitly for that reason."""
    token = _recorder.set(sink)
    try:
        yield sink
    finally:
        try:
            _recorder.reset(token)
        except ValueError:  # closed from a different context; nothing to undo
            pass


async def record(
    events: AsyncIterator[pb.Event], sink: Sink | None = None
) -> AsyncIterator[pb.Event]:
    """Tee: every event hits the sink on its way to the wire. Explicit sink
    wins; otherwise the ambient one, which defaults to NullSink."""
    sink = sink if sink is not None else _recorder.get()
    async for ev in events:
        await sink.emit(ev)
        yield ev


@asynccontextmanager
async def xml_capture(path: str):
    """The usual server-side stack: buffered, off-loop, incremental XML."""
    async with XmlSink(path) as xml, BufferedSink(xml) as sink:
        yield sink


@asynccontextmanager
async def no_capture():
    yield NullSink()


# ---------------------------------------------------------------------------
# 6. The servicer. The only place that knows a capture exists.
# ---------------------------------------------------------------------------

Producer = Callable[[pb.CaptureRequest], AsyncIterator[pb.Event]]
CaptureFor = Callable[[pb.CaptureRequest], Any]  # -> async context manager of Sink


class CaptureServicer(pb_grpc.CaptureServicer):
    def __init__(self, produce: Producer, capture_for: CaptureFor | None = None):
        self._produce = produce
        self._capture_for = capture_for or (lambda req: no_capture())

    async def Stream(self, request: pb.CaptureRequest, context) -> AsyncIterator[pb.Event]:
        # The sink is passed, not ambient: this handler is an async generator,
        # and a ContextVar set in one is not resettable from the task that
        # closes it. See recording().
        async with self._capture_for(request) as sink:
            async for ev in record(self._produce(request), sink):
                yield ev
        # Leaving the `async with` flushes and closes the file -- including
        # when the client cancels, because grpc.aio closes this generator and
        # the context managers unwind as usual.


async def serve(
    produce: Producer,
    capture_for: CaptureFor | None = None,
    address: str = "127.0.0.1:0",
) -> tuple[grpc.aio.Server, int]:
    server = grpc.aio.server()
    pb_grpc.add_CaptureServicer_to_server(CaptureServicer(produce, capture_for), server)
    port = server.add_insecure_port(address)
    await server.start()
    return server, port


# ---------------------------------------------------------------------------
# 7. The renderer. Client-side, and identical for live streams and replays --
#    a grpc.aio call object and read_xml() are both just async iterators of
#    Event.
# ---------------------------------------------------------------------------


def _cell(v: Any, width: int) -> str:
    """Format one value and fit it to the column. Numbers right, text left."""
    if isinstance(v, bool):
        text, pad = str(v), str.ljust
    elif isinstance(v, float):
        text, pad = f"{v:.1f}", str.rjust
    elif isinstance(v, int):
        text = (
            f"{v / 1e9:.1f}G" if v >= 1_000_000_000
            else f"{v / 1e6:.1f}M" if v >= 1_000_000
            else str(v)
        )
        pad = str.rjust
    else:
        text, pad = str(v), str.ljust
    text = text[: width - 1] if len(text) >= width else text
    return pad(text, width - 1) + " "


async def consume(events: AsyncIterator[pb.Event], *, widths: Iterable[int] = ()) -> int:
    """Render each table as it streams in. Returns the total row count."""
    cols: list[str] = []
    w: list[int] = []
    total = 0
    async for ev in events:
        match ev.WhichOneof("kind"):
            case "table_start":
                start = ev.table_start
                desc = row_class(start.row_type).DESCRIPTOR
                # the only narrowing in the system: the capture got every
                # field, the table renders these.
                cols = list(start.columns) or list(ui_columns(desc))
                w = list(widths) or [max(12, len(c) + 2) for c in cols]
                print(f"\n  [{start.name}]")
                print("  " + "".join(c[: n - 1].ljust(n) for c, n in zip(cols, w)))
                print("  " + "".join("-" * (n - 1) + " " for n in w))
            case "table_row":
                row = unpack_row(ev.table_row.row)
                total += 1
                print("  " + "".join(_cell(getattr(row, c), n) for c, n in zip(cols, w)))
            case "table_close":
                print(f"  [{ev.table_close.rows} rows]")
    return total
