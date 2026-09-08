# Generate the _pb2 modules first, e.g. from the directory that contains `myorg/`:
#     protoc --python_out=. myorg/options.proto myorg/data.proto
#
# Run the demo with:  python -m myorg.render   (or: python render.py)

try:
    from . import options_pb2, data_pb2
except ImportError:  # allow running as a plain script, not just as a package
    import options_pb2, data_pb2


def render_enum_value(enum_type, number):
    """Return the human-facing text for an enum value.

    Prefers the (myorg.display_name) option, falling back to the raw enum
    constant name when no display_name was set.
    """
    value_desc = enum_type.values_by_number[number]
    display_name = value_desc.GetOptions().Extensions[options_pb2.display_name]
    return display_name or value_desc.name


def render_field(msg, field):
    """Render a single field's value using its (myorg.render_hint) option."""
    hint = field.GetOptions().Extensions[options_pb2.render_hint]

    # Enum fields are shown via their display_name option instead of the number.
    if field.type == field.TYPE_ENUM:
        return render_enum_value(field.enum_type, getattr(msg, field.name))

    value = getattr(msg, field.name)
    if not value and hint.placeholder:
        return hint.placeholder
    return str(value)


def render_message(msg):
    """Render every renderable, visible field of a message as "LABEL: value" lines."""
    lines = []
    for field in msg.DESCRIPTOR.fields:
        opts = field.GetOptions()
        if not opts.HasExtension(options_pb2.render_hint):
            continue  # field opted out of rendering
        hint = opts.Extensions[options_pb2.render_hint]
        if not hint.visible:
            continue
        label = hint.label or field.name
        lines.append("{}: {}".format(label, render_field(msg, field)))
    return "\n".join(lines)


def build_sample_customer():
    # `address` is deliberately left unset so the placeholder shows through.
    return data_pb2.Customer(
        id=42,
        status=data_pb2.STATUS_ACTIVE,
    )


if __name__ == "__main__":
    customer = build_sample_customer()
    print(render_message(customer))
    # Expected output:
    #   ID: 42
    #   ADDR: no known address        <- placeholder, because address is empty
    #   STATUS: Active                <- display_name for STATUS_ACTIVE

    # Reading a single status directly, without rendering the whole message:
    status_text = render_enum_value(
        data_pb2.Customer.DESCRIPTOR.fields_by_name["status"].enum_type,
        customer.status,
    )
    print("\nstatus display name:", status_text)
