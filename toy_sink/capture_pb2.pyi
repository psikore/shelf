from google.protobuf import any_pb2 as _any_pb2
from google.protobuf import descriptor_pb2 as _descriptor_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor
UI_FIELD_NUMBER: _ClassVar[int]
ui: _descriptor.FieldDescriptor

class TableStartEvent(_message.Message):
    __slots__ = ("name", "row_type", "columns")
    NAME_FIELD_NUMBER: _ClassVar[int]
    ROW_TYPE_FIELD_NUMBER: _ClassVar[int]
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    name: str
    row_type: str
    columns: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, name: _Optional[str] = ..., row_type: _Optional[str] = ..., columns: _Optional[_Iterable[str]] = ...) -> None: ...

class TableRowEvent(_message.Message):
    __slots__ = ("row",)
    ROW_FIELD_NUMBER: _ClassVar[int]
    row: _any_pb2.Any
    def __init__(self, row: _Optional[_Union[_any_pb2.Any, _Mapping]] = ...) -> None: ...

class TableCloseEvent(_message.Message):
    __slots__ = ("name", "rows")
    NAME_FIELD_NUMBER: _ClassVar[int]
    ROWS_FIELD_NUMBER: _ClassVar[int]
    name: str
    rows: int
    def __init__(self, name: _Optional[str] = ..., rows: _Optional[int] = ...) -> None: ...

class Event(_message.Message):
    __slots__ = ("table_start", "table_row", "table_close")
    TABLE_START_FIELD_NUMBER: _ClassVar[int]
    TABLE_ROW_FIELD_NUMBER: _ClassVar[int]
    TABLE_CLOSE_FIELD_NUMBER: _ClassVar[int]
    table_start: TableStartEvent
    table_row: TableRowEvent
    table_close: TableCloseEvent
    def __init__(self, table_start: _Optional[_Union[TableStartEvent, _Mapping]] = ..., table_row: _Optional[_Union[TableRowEvent, _Mapping]] = ..., table_close: _Optional[_Union[TableCloseEvent, _Mapping]] = ...) -> None: ...

class Process(_message.Message):
    __slots__ = ("pid", "name", "description", "cpu", "memory", "exe", "cmdline", "user", "parent_pid", "threads", "elevated")
    PID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    CPU_FIELD_NUMBER: _ClassVar[int]
    MEMORY_FIELD_NUMBER: _ClassVar[int]
    EXE_FIELD_NUMBER: _ClassVar[int]
    CMDLINE_FIELD_NUMBER: _ClassVar[int]
    USER_FIELD_NUMBER: _ClassVar[int]
    PARENT_PID_FIELD_NUMBER: _ClassVar[int]
    THREADS_FIELD_NUMBER: _ClassVar[int]
    ELEVATED_FIELD_NUMBER: _ClassVar[int]
    pid: int
    name: str
    description: str
    cpu: float
    memory: int
    exe: str
    cmdline: str
    user: str
    parent_pid: int
    threads: int
    elevated: bool
    def __init__(self, pid: _Optional[int] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., cpu: _Optional[float] = ..., memory: _Optional[int] = ..., exe: _Optional[str] = ..., cmdline: _Optional[str] = ..., user: _Optional[str] = ..., parent_pid: _Optional[int] = ..., threads: _Optional[int] = ..., elevated: _Optional[bool] = ...) -> None: ...

class CaptureRequest(_message.Message):
    __slots__ = ("target",)
    TARGET_FIELD_NUMBER: _ClassVar[int]
    target: str
    def __init__(self, target: _Optional[str] = ...) -> None: ...
