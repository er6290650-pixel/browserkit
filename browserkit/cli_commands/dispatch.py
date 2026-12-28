"""CLI command dispatch for the main parser (keeps cli.main focused on I/O and errors)."""
from .dispatch_cmds import _DONE, HANDLERS


def dispatch_command(cmd, args, parser, p, out, doctor_fn):
    for handler in HANDLERS:
        matched = [False]

        def _out(obj, code=0):
            matched[0] = True
            out(obj, code)
            return _DONE

        res = handler(cmd, args, parser, p, _out, doctor_fn)
        if res is not None or matched[0]:
            return None if res is _DONE else res
    return out({"ok": False, "error": f"未知命令: {cmd}"}, 1)
