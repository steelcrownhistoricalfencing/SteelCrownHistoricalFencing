"""Commands for whoever runs the server: python membership_admin.py check | setup | new-admin EMAIL NAME | open-backup FILE OUTPUT"""
import getpass
import os
from pathlib import Path
import sys

from membership import Membership
from membership_billing import is_live, live_problems
from membership_store import open_backup


def main(args, env=os.environ, ask=getpass.getpass):
    command = args[0] if args else ""
    if command == "check":
        problems = live_problems(env)
        return "\n".join([f"Mode: {'live' if is_live(env) else 'test'}", "Blocking real payments:" if problems else "Nothing blocks real payments."] + ["- " + p for p in problems])
    if command == "open-backup" and len(args) == 3:
        target = Path(args[2])
        if target.exists():
            return f"{target} already exists. Choose a new file name."
        target.write_bytes(open_backup(Path(args[1]).read_bytes(), ask("Backup passphrase: ")))
        return f"Opened into {target}"
    if command not in {"setup", "new-admin"} or (command == "new-admin" and len(args) < 3):
        return __doc__
    app = Membership(env)
    if not app.enabled():
        return "Memberships aren't configured. Run the check command."
    if command == "setup":
        app.billing.set_up()
        return "Stripe is set up."
    return f"Send this privately. It works once, for 24 hours:\n{app.base}/club/setup/{app.store.new_token('admin', args[1].lower(), ' '.join(args[2:]))}"


if __name__ == "__main__":
    print(main(sys.argv[1:]))
