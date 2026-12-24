"""D-Bus monitor fixtures for the speech-check harness tests."""


def synthesis_request(
    destination: str, *arguments: str, sender: str = ":1.21", serial: int = 13
) -> str:
    header = (
        f"method call time=1.23 sender={sender} -> "
        f"destination={destination} serial={serial} path=/ai/piper/Speech/Provider; "
        "interface=org.freedesktop.Speech.Provider; member=Synthesize\n"
    )
    return header + "".join(f'   string "{argument}"\n' for argument in arguments)


def synthesis_reply(
    reply_serial: int,
    error_name: str | None = None,
    sender: str = ":1.6",
    destination: str = ":1.21",
) -> str:
    if error_name:
        return (
            f"method error time=1.24 sender={sender} -> destination={destination} "
            f"serial=14 reply_serial={reply_serial} error_name={error_name}\n"
        )
    return (
        f"method return time=1.24 sender={sender} -> destination={destination} "
        f"serial=14 reply_serial={reply_serial}\n"
    )


def synthesis_exchange(
    destination: str, *arguments: str, serial: int = 13
) -> str:
    return synthesis_request(destination, *arguments, serial=serial) + synthesis_reply(
        serial, sender=destination
    )
