Converted and verified over a real grpc.aio socket. toy_sink.py is untouched; the dataclass version of the two files is backed up at %TEMP%\claude\...\scratchpad\dataclass_version\ in case you want to diff against it.

capture.proto — now the single source of truth

extend google.protobuf.FieldOptions {
  bool ui = 50001;          // render in the table; the capture gets every field
}

message Event {
  oneof kind {
    TableStartEvent table_start = 1;
    TableRowEvent   table_row   = 2;
    TableCloseEvent table_close = 3;
  }
}
message TableRowEvent { google.protobuf.Any row = 1; }

message Process {
  uint32 pid  = 1 [(ui) = true];
  string name = 2 [(ui) = true];
  string description = 3;   // ...nine more, captured but not rendered
}

service Capture { rpc Stream(CaptureRequest) returns (stream Event); }
The ui visibility flag survives the port as a custom FieldOptions extension — that's the protobuf equivalent of the dataclass metadata, and it lives in the schema rather than beside it. Any on the row keeps the servicer, sinks and renderer generic: a new table means a new message, not an edit to Event. If your table set is fixed and you'd rather not pay the unpack, the proto comments the oneof alternative.

Regenerate with the command in the proto header; the checked-in capture_pb2*.py came from grpcio-tools 1.83 / protobuf 7.36.

What actually changed in consumer.py
Only three things, which is the point:

The schema walk. dataclasses.fields(rt) → rt.DESCRIPTOR.fields, and ROW_TYPES is gone entirely — the descriptor pool already is the registry (consumer.py:50-62). "capture.Process" in an XML file round-trips back to the class via FindMessageTypeByName + GetMessageClass, so importing your _pb2 module is all the registration there is.
Visibility reads f.GetOptions().Extensions[pb.ui] (consumer.py:64-71). Same fallback rule as before: a message with no annotations renders every field, so you only start marking once a message outgrows its table.
Dispatch is ev.WhichOneof("kind") rather than structural pattern matching — protobuf messages have no __match_args__, and case pb.Event(table_start=x) would match every event since proto3 submessage access always returns a default.
XmlSink, BufferedSink, read_xml and consume are otherwise the same code.

The gRPC-specific parts
The tee moved inside the servicer (consumer.py:377-386):


async def Stream(self, request, context):
    async with self._capture_for(request) as sink:
        async for ev in record(self._produce(request), sink):
            yield ev
capture_for(request) is per-RPC policy, so the capture path can depend on the caller — or return no_capture() for clients you don't archive. Client side, the call object is already an async iterator of Event, so rendering live and rendering a replay are the same call: await consume(call) and await consume(read_xml(path)).

Two bugs the cancellation test found
Worth flagging, because both are grpc.aio-specific and neither shows up in the happy path:

ContextVar reset across tasks. The ambient recording(sink) wrapper crashed with ValueError: Token was created in a different Context the moment a client cancelled. When grpc.aio tears down a stream it closes the handler's async generator from a different task, so the token set inside the generator is no longer resettable. Setting a ContextVar inside an async generator is simply not safe — so the servicer now passes the sink explicitly, record() takes it as an argument, and recording() stays for in-process/test pipelines with a defensive reset and a comment explaining why (consumer.py:325-350).

Flush racing the close on cancel. BufferedSink.__aexit__ returned early when cancelled, letting XmlSink close the document while queued rows were still being written. It now finishes the drain even while being cancelled (consumer.py:238-250) — which is the normal path here, since "client hung up" is how most captures end.

Verified after the fixes, no stray task exceptions:

case	client	capture file
normal run	5 rows rendered, 2 columns	well-formed, 11 columns, 5 rows
cancel, idle queue	cancelled at 2 rows	well-formed, 2 rows
cancel, 20k-row flood with backlog	cancelled at 50 rows	well-formed, 52 rows
producer raises mid-scan	AioRpcError UNKNOWN	well-formed, 1 row, table closed
The 52-vs-50 in the flood case is correct, not a leak: the server had run ahead of the client by two rows when the cancel landed, and the capture is an honest record of what was collected.

One thing I'd change before production: the crashing producer surfaces to the client as bare UNKNOWN. Set a real status via context.abort(grpc.StatusCode.INTERNAL, ...) in the servicer's exception path so the UI can distinguish "scan failed" from "connection died" — I left it out because it's your error-taxonomy decision, not the pattern's