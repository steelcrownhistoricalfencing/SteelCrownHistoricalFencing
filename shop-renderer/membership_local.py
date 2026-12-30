"""Try the membership test version on this computer: python membership_local.py

Reads MEMBERSHIP_STRIPE_TEST_KEY from ~/.steelcrown/keys.env, creates any missing
test prices in Stripe, then serves http://localhost:8766/membership to this PC only.
"""
from pathlib import Path
from wsgiref.simple_server import make_server

from membership import JOIN, PATHS, Membership

PORT = 8766


def load(path=Path.home() / ".steelcrown" / "keys.env"):
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8-sig").splitlines() if "=" in line)
    saved = {key.strip(): value.strip().strip("\"'") for key, value in pairs}
    return {"MEMBERSHIP_STRIPE_TEST_KEY": saved.get("MEMBERSHIP_STRIPE_TEST_KEY", ""),
            "MEMBERSHIP_BASE_URL": f"http://localhost:{PORT}"}


def main():
    membership = Membership(load())
    if not membership.enabled():
        raise SystemExit("Add MEMBERSHIP_STRIPE_TEST_KEY=rk_test_... to ~/.steelcrown/keys.env first.")
    membership.set_up()

    def app(environ, start_response):
        if environ["PATH_INFO"] in PATHS:
            return membership.handle(environ, start_response)
        start_response("303 See Other", [("Location", JOIN)])
        return [b""]
    with make_server("127.0.0.1", PORT, app) as server:
        print(f"Open http://localhost:{PORT}{JOIN}  (Ctrl+C to stop)", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
