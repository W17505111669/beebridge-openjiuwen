import sys

def offline(event, args):
    if event == "socket.connect" and args[0].family in (2, 23):
        caller = sys._getframe(1)
        if (caller.f_globals.get("__name__") == "socket" and caller.f_code.co_name == "socketpair"
                and args[1][0] in ("127.0.0.1", "::1")):
            return  # Windows asyncio wakeup pipe
        raise RuntimeError("Network disabled during fixture replay")

sys.addaudithook(offline)
