"""Look and wording of the membership pages. Every value from a person is escaped here."""
from datetime import datetime
import json
import re
from zoneinfo import ZoneInfo

from owner_review import esc
from membership_billing import month_start
from membership_ratings import fighter_url
from storefront import CONTACT, SITE

CLUB_TIME = ZoneInfo("America/New_York")
LOGO = SITE + "/assets/Logo.png"
STATUS = {"active": ("Paid", "ok", "✓"), "past_due": ("Payment failed", "warn", "!"), "paused": ("Paused", "calm", "II"),
          "ending": ("Canceled", "plain", "×"), "ended": ("Former member", "plain", "×"), "drop_in": ("Drop-in", "blue", "1"), "none": ("Not signed up", "calm", "–")}
FILTERS = (("all", "All"), ("active", "Paid"), ("past_due", "Failed"), ("paused", "Paused"), ("ending", "Canceled"), ("drop_in", "Drop-in"), ("none", "Not signed up"), ("ended", "Former"), ("todo", "To do"))
STYLE = """
*{box-sizing:border-box;min-width:0}[hidden]{display:none!important}body{color-scheme:dark;--bg:#0c0c0e;--panel:#17171b;--up:#212127;--line:#33333b;--ink:#f1f0f3;--soft:#b3b1ba;margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Inter,system-ui,sans-serif}
h1,h2,h3,.fig,.pass strong{font-family:"Saira Semi Condensed",Inter,sans-serif;line-height:1.1;margin:0}h1{font-size:clamp(32px,5vw,46px);overflow-wrap:anywhere}h2{font-size:23px}h3{font-size:18px}p{margin:0}a{color:#eda9b5}
button,.btn{font:inherit;min-height:44px;border-radius:8px;border:1px solid var(--line);background:var(--up);padding:9px 16px;font-weight:600;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;justify-content:center;color:var(--ink)}button:hover,.btn:hover{border-color:#c3c4c8}.main{background:#a0394a;border-color:#a0394a}.main:hover{background:#b4455a}
:focus-visible{outline:2px solid #eda9b5;outline-offset:2px}.soft{color:var(--soft)}.sm{font-size:14px}
.top{background:#000;border-bottom:1px solid var(--line);padding:12px max(16px,calc(50vw - 600px));display:flex;align-items:center;gap:12px;font-weight:600;flex-wrap:wrap}.top img{width:48px;height:48px}.top a.home{color:var(--ink);text-decoration:none;display:flex;align-items:center;gap:12px}.top nav{margin-left:auto;display:flex;gap:4px;align-items:center}.top nav a,.top nav button{min-height:44px;padding:0 12px;display:flex;align-items:center;background:none;border:0;border-bottom:3px solid transparent;border-radius:0;color:var(--soft);font-weight:500;text-decoration:none;white-space:nowrap}.top nav a:hover,.top nav button:hover{color:var(--ink)}.top nav a[aria-current]{color:var(--ink);font-weight:600;border-color:#c4586c}
.test{background:#26262c;padding:8px max(16px,calc(50vw - 600px));font-size:14px}main{max-width:1232px;margin:auto;padding:clamp(24px,4vw,44px) 16px 64px;display:grid;gap:22px}main.narrow{max-width:600px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:clamp(16px,2.4vw,24px)}.gap{display:grid;gap:14px;align-content:start}.head{display:flex;flex-wrap:wrap;gap:12px 20px;align-items:end;justify-content:space-between}.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.two{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:22px;align-items:start}.col{display:grid;gap:22px}.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(112px,1fr));gap:22px 16px;margin-top:18px}.fig{font-size:38px;font-weight:700;display:block}
.bars{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;height:180px;margin-top:16px;border-bottom:1px solid var(--line)}.bars div{display:flex;flex-direction:column;justify-content:end;text-align:center;font-size:13px;color:var(--soft)}.bars i{display:block;background:#8f9097;border-radius:4px 4px 0 0;margin:4px auto 0;width:min(100%,44px)}.bars .now{color:var(--ink);font-weight:700}.bars .now i{background:#c4586c}.mon{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;text-align:center;font-size:13px;color:var(--soft);padding-top:6px}
.alert{background:#2c2413;border-color:#6d5520;display:flex;flex-wrap:wrap;gap:14px;align-items:center;justify-content:space-between}.alert>div:first-child{flex:1 1 300px;display:grid;gap:5px}.panel:not(.gap)>h2+.line,.panel:not(.gap)>h2+p{margin-top:12px}.line small{display:block;font-size:14px;color:var(--soft)}.good{background:#15291a;border-color:#2f6a3c}
table{width:100%;border-collapse:collapse}th{text-align:left;font-size:14px;color:var(--soft);font-weight:500;padding:8px 10px}td{padding:12px 10px;border-top:1px solid var(--line);overflow-wrap:anywhere}tbody tr{position:relative}tbody tr:hover{background:var(--up)}td a{color:var(--ink);font-weight:600;text-underline-offset:4px}td a::after{content:"";position:absolute;inset:0}
.tag{display:inline-flex;gap:7px;align-items:center;font-weight:600;font-size:14px;white-space:nowrap}.tag::before{content:attr(data-i);width:20px;height:20px;border-radius:50%;display:grid;place-items:center;font-size:12px;background:var(--c);color:#0c0c0e;font-weight:800}.ok{--c:#57c06a}.warn{--c:#fab219}.calm{--c:#9aa3b5}.plain{--c:#e6e6ea}.blue{--c:#7fb0e8}
.filters a[aria-current]{background:var(--ink);color:#111}input,textarea,select{font:inherit;color:inherit;background:#0c0c0e;border:1px solid #5a5a65;border-radius:8px;min-height:46px;padding:10px 12px;width:100%}input[type=checkbox]{width:22px;min-height:22px;flex:none}textarea{min-height:110px}input:not([type=checkbox]),textarea,select{font-weight:400}input[type=checkbox]{accent-color:#c4586c}::placeholder{color:#8f8d97}::file-selector-button{font:inherit;font-weight:600;color:var(--ink);background:var(--up);border:1px solid var(--line);border-radius:6px;padding:4px 12px;margin-right:12px}label{display:grid;gap:6px;font-weight:600;font-size:15px}label.check{display:flex;gap:10px;align-items:center;font-weight:500}
.pass{aspect-ratio:1.6;background:linear-gradient(135deg,#2b2b31,#08080a 62%);border:1px solid #5b5b64;border-radius:18px;padding:clamp(16px,3vw,28px);display:flex;flex-direction:column;justify-content:space-between;position:relative;overflow:hidden}.pass .logo{position:absolute;right:4%;top:6%;width:46%;mix-blend-mode:screen;opacity:.62}.pass>div{display:flex;gap:14px;align-items:center;z-index:1}.pass strong{font-size:clamp(24px,4vw,36px);display:block;overflow-wrap:anywhere}.face{width:72px;height:72px;border-radius:50%;object-fit:cover;border:2px solid #c3c4c8;flex:none}
.line{display:flex;justify-content:space-between;gap:14px;padding:12px 0;border-top:1px solid var(--line);flex-wrap:wrap}.line>*{overflow-wrap:anywhere}.hero{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(180px,.8fr);gap:24px;align-items:center}.hero img{mix-blend-mode:screen;width:min(100%,320px);justify-self:center}summary{cursor:pointer;font-weight:600;min-height:44px;display:flex;align-items:center;gap:10px;list-style:none}summary::-webkit-details-marker{display:none}summary::before{content:"";flex:none;width:8px;height:8px;border:solid var(--soft);border-width:0 2px 2px 0;transform:rotate(-45deg);margin-left:2px}details[open]>summary::before{transform:rotate(45deg)}summary:hover{text-decoration:underline;text-underline-offset:4px}details form{margin-top:10px}
.albums{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:16px;margin-top:16px}.album a{color:var(--ink);text-decoration:none;display:grid;gap:8px;font-size:15px}.album a:hover strong{text-decoration:underline}.album img,.album .blank{width:100%;aspect-ratio:1.9;object-fit:cover;border-radius:8px;border:1px solid var(--line);background:var(--up);display:grid;place-items:center;color:var(--soft)}
fieldset{border:0;padding:0;margin:0}legend{font-weight:600;font-size:15px;padding:0 0 6px}.ticks{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:0 14px}.ticks .check{min-height:44px}.wide{width:100%;border-radius:8px}
.note{border-top:1px solid var(--line);padding:14px 0 4px;margin-top:14px;display:grid;gap:6px}.note .text{white-space:pre-wrap;overflow-wrap:anywhere}
.rates{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:18px;margin:16px 0}.rates>div{display:flex;flex-direction:column;border-left:3px solid #a0394a;padding-left:14px}.rates .sm:first-child{flex:1}
@media(max-width:820px){.two{grid-template-columns:minmax(0,1fr)}}@media(max-width:640px){thead{display:none}tr{display:grid;grid-template-columns:1fr auto;padding:8px 0;border-top:1px solid var(--line)}td{border:0;padding:3px 0}td:nth-child(even){text-align:right}td:last-child{grid-column:1/-1;text-align:left}td:empty{display:none}.hero{grid-template-columns:1fr}.hero img{width:150px;grid-row:1;justify-self:start}.top{padding-bottom:0}.top:not(:has(nav)){padding-bottom:12px}.top img{width:40px;height:40px}.top nav{flex:1 0 100%;margin:0 -12px;justify-content:space-between}.top nav a,.top nav button{padding:0 clamp(6px,3vw,12px)}.actions,.actions form{flex:1 1 100%;display:grid}}
"""


BANNER = "<!--banner-->"  # Replaced when sent, so real payments never show the test notice.
TEST_BANNER = '<div class="test"><strong>Test version.</strong> No real money moves.</div>'


def usd(cents):
    return f"${cents // 100:,}" if cents % 100 == 0 else f"${cents / 100:,.2f}"


def local(stamp):
    return datetime.fromtimestamp(stamp, CLUB_TIME)


def day(stamp, year=False):
    d = local(stamp)
    return f"{d:%B} {d.day}" + (f", {d.year}" if year else "")


def near(stamp, now):
    """The year only when it isn't this one."""
    return day(stamp, local(stamp).year != local(now).year)


def nth(n):
    return f"{n}{'th' if 4 <= n <= 20 or n % 10 not in (1, 2, 3) else ('st', 'nd', 'rd')[n % 10 - 1]}"


def count(n):
    return f"{n} drop-in{'' if n == 1 else 's'}"


def line(label, value):
    return f'<div class="line"><span class="soft">{label}</span><span>{value}</span></div>'


def call(number):
    return f'<a href="tel:{esc(re.sub(r"[^0-9+]", "", number.split("x")[0]))}">{esc(number)}</a>' if number else ""


def tabs(items, here, action, csrf):
    links = "".join(f'<a href="{url}"{" aria-current=page" if name == here else ""}>{name}</a>' for name, url in items)
    return f'<nav aria-label="Menu">{links}{button(action, "Sign out", csrf)}</nav>'


def member_nav(csrf, here=""):
    return tabs((("Account", "/account"), ("Profile", "/account/profile")), here, "/account/sign-out", csrf)


def tag(status, label=None):
    text, css, icon = STATUS[status]
    return f'<span class="tag {css}" data-i="{icon}">{label or text}</span>'


def button(action, label, csrf, css="", **fields):
    hidden = "".join(f'<input type="hidden" name="{k}" value="{esc(v)}">' for k, v in fields.items())
    return f'<form method="post" action="{esc(action)}"><input type="hidden" name="csrf" value="{esc(csrf)}">{hidden}<button class="{css}">{label}</button></form>'


def field(name, label, value="", kind="text", extra="required maxlength=100"):
    return f'<label>{label}<input name="{name}" type="{kind}" value="{esc(value or "")}" {extra}></label>'


def page(title, body, *, nav="", narrow=False, home=SITE + "/", script=""):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)} · Steel Crown</title><link rel="icon" href="{LOGO}"><link rel="apple-touch-icon" href="{LOGO}"><link rel="manifest" href="/account/app.webmanifest">'
            '<meta name="theme-color" content="#000000"><meta name="apple-mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-title" content="Steel Crown">'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&amp;family=Saira+Semi+Condensed:wght@600;700&amp;display=swap">'
            f'<style>{STYLE}</style></head><body>{BANNER}'
            f'<header class="top"><a class="home" href="{home}"><img src="{LOGO}" alt="">Steel Crown Historical Fencing</a>{nav}</header>'
            f'<main class="{"narrow" if narrow else ""}">{body}</main>{script}</body></html>')


def message(title, text, action="", *, nav=""):
    return page(title, f'<h1>{esc(title)}</h1><section class="panel gap"><p>{esc(text)}</p>{action}<p class="soft sm">Need help? Email <a href="mailto:{CONTACT}">{CONTACT}</a>.</p></section>', narrow=True, nav=nav)


def notice(text):
    return f'<section class="panel good" role="status"><strong>{esc(text)}</strong></section>' if text else ""


# Emails ----------------------------------------------------------------------
EMAIL_BUTTONS = (("/account/sign-in/", "Sign in"), ("/account/email/", "Confirm my email"), ("/account", "Open my account"), ("/join/", "Set up my membership"),
                 ("/drop-in/", "Pay $20"), ("/Waiver/", "Open the waiver"), ("/club/setup/", "Set up my login"), ("/club", "Open the dashboard"))


def email(title, text):
    """The designed version of a plain email. A line that is only a link becomes a button, and a code is shown large."""
    parts = []
    for block in text.split("\n\n"):
        for row in block.split("\n"):
            code = re.fullmatch(r"Your code is (\d{6})", row)
            if re.fullmatch(r"https?://\S+", row):
                label = next((name for path, name in EMAIL_BUTTONS if path in row), "Open")
                parts.append(f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:4px 0 22px"><tr><td style="background:#a0394a;border-radius:8px"><a href="{esc(row)}" style="display:inline-block;padding:13px 24px;color:#ffffff;font-weight:600;text-decoration:none">{label}</a></td></tr></table>')
            elif code:
                parts.append(f'<p style="margin:0 0 18px">Your code is</p><p style="margin:0 0 22px;font-size:36px;font-weight:700;letter-spacing:6px;color:#111114">{code[1]}</p>')
            elif row:
                parts.append(f'<p style="margin:0 0 18px">{esc(row)}</p>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title></head><body style="margin:0;padding:0;background:#ececef"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#ececef"><tr><td align="center" style="padding:24px 12px">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:12px;overflow:hidden;font-family:Arial,Helvetica,sans-serif;font-size:16px;line-height:1.55;color:#2b2b31">'
            f'<tr><td style="background:#000000;padding:16px 28px"><table role="presentation" cellpadding="0" cellspacing="0"><tr><td><img src="{LOGO}" width="56" height="56" alt="" style="display:block"></td><td style="padding-left:14px;color:#ffffff;font-size:17px;font-weight:700">Steel Crown Historical Fencing</td></tr></table></td></tr>'
            f'<tr><td style="padding:30px 28px 10px"><h1 style="margin:0 0 20px;font-size:25px;line-height:1.25;color:#111114">{esc(title)}</h1>{"".join(parts)}</td></tr>'
            f'<tr><td style="padding:16px 28px 24px;border-top:1px solid #e2e2e6;font-size:13px;color:#5d5d66">Steel Crown Historical Fencing, Belmont, North Carolina<br>Questions? Reply to this email.</td></tr></table></td></tr></table></body></html>')


# Links people are sent ------------------------------------------------------
def try_a_class():
    return page("Come try a class", (
        f'<section class="hero"><div class="gap"><h1>Come try a class</h1><p style="font-size:18px">Longsword and historical fencing in Belmont, just outside Charlotte.</p>'
        f'<p class="soft">Membership opens by invitation after your first class. Already invited? Use the newest link we sent you. Links last 14 days and work once.</p></div><img src="{LOGO}" alt="Steel Crown Historical Fencing logo"></section>'
        f'<section class="panel gap"><h2>Your first class is free</h2><p class="soft">Tell us which day you\'d like to come and whether you\'ve fenced before, so we know to expect you.</p><p><a class="btn main" href="mailto:{CONTACT}?subject=First%20class">Message us</a></p><p class="soft sm">{CONTACT}</p></section>'
        '<p>Already a member? <a href="/account">Sign in to your account</a></p>'))


def terms(link, now):
    """What an invite charges, and when."""
    if link["on_first"]:
        month, following = (local(month_start(now, ahead) + 43200) for ahead in (0, 1))
        return f"<strong>$60 today</strong> for {month:%B}, then $60 on the 1st of each month, starting {following:%B} 1."
    later = link["first_payment"]
    start = later or now
    due = f"<strong>Nothing today</strong>, then $60 on the {nth(local(start).day)} of each month, starting {day(start)}." if later else f"<strong>$60 today</strong>, then $60 on the {nth(local(start).day)} of each month."
    if local(start).day > 28:
        due += " Shorter months use their last day."
    return due


def join(link, action, now):
    due, first = terms(link, now), esc(link["name"].split()[0])
    hello, text = (f"Hi {first}, let's set up your membership", "We're moving payments from Spond to our own website. This link is just for you.") if link["on_first"] else (f"Ready to join us, {first}?", "Thanks for training with us. This invite is just for you.")
    return page("Join Steel Crown", (
        f'<section class="hero"><div class="gap"><h1>{hello}</h1><p style="font-size:18px">{text}</p><p class="soft">It takes about a minute, and you can cancel anytime.</p></div><img src="{LOGO}" alt="Steel Crown Historical Fencing logo"></section>'
        f'<div class="two"><form class="panel gap" method="post" action="{esc(action)}"><h2>Membership</h2><span class="fig">$60 a month</span><p class="soft">Every class, every week.</p>'
        f'{field("name", "Name", link["name"], extra="required maxlength=100 autocomplete=name")}{field("email", "Email", link["email"], "email", "readonly")}<p>{due}</p><button class="main">Continue to payment</button><p class="soft sm">Your card details go straight to Stripe.</p></form>'
        f'<section class="panel gap"><h2>Good to know</h2><p>If you cancel, you can keep training until the month you paid for ends.</p><p class="soft">Payments aren\'t refunded for a month that has already started. If something comes up, talk to us.</p><p class="soft">We keep your name, contact details and payment history to run your membership. Only the club\'s admins can see them, and we\'ll delete them if you ask.</p><p class="soft">Your invite stays open until {day(link["expires"])}.</p></section></div>'))


def drop_in(link, action):
    return page("Pay for your class", (
        f'<h1>Hi {esc(link["name"].split()[0])}, pay for your class</h1><form class="panel gap" method="post" action="{esc(action)}"><span class="fig">$20</span><p>One drop-in class. Nothing renews.</p>'
        f'<input type="hidden" name="name" value="{esc(link["name"])}"><button class="main">Pay $20</button><p class="soft sm">You\'ll also get a free account that keeps track of your drop-ins. This link works until {day(link["expires"])}.</p></form>'), narrow=True)


# Member account ---------------------------------------------------------------
def sign_in_code(email, ticket, error=""):
    """The same page whether or not the email has an account. The code also works where the link can't open, like a home screen app."""
    return page("Check your email", (f'<h1>Check your email</h1>{warn(error)}<form class="panel gap" method="post" action="/account/sign-in"><p>If <strong>{esc(email)}</strong> has an account, a sign-in email is on its way. Tap its button, or type its code here. It works for 15 minutes.</p>'
        f'<input type="hidden" name="ticket" value="{esc(ticket)}"><input type="hidden" name="email" value="{esc(email)}">{CODE}<button class="main">Sign in</button><p class="soft sm">Nothing after a minute? Check your spam folder, or <a href="/account/sign-in">try again</a>.</p></form>'), narrow=True)


def sign_in(error=""):
    return page("Sign in", ('<h1>Sign in</h1>' + warn(error) + '<form class="panel gap" method="post" action="/account/sign-in"><p class="soft">We\'ll email you a link and a code. No password needed.</p>'
                            + field("email", "Email", kind="email", extra="required maxlength=254 autocomplete=email") + '<button class="main">Email me</button></form>'), narrow=True)


def confirm(title, text, action, label):
    """A button, because email scanners open links by themselves."""
    return page(title, f'<h1>{title}</h1><form class="panel gap" method="post" action="{esc(action)}"><p>{esc(text)}</p><button class="main">{label}</button></form>', narrow=True)


def payment_lines(payments, *, manage=None, on_first=False):
    """Newest six first, with the rest one tap away. Someone who pays on the 1st pays for that calendar month."""
    rows = []
    for p in payments:
        state = ("Refunded" if p["refunded"] >= p["amount"] else f'{usd(p["amount"])}, {usd(p["refunded"])} refunded' if p["refunded"] else f'{usd(p["amount"])} paid' if p["status"] == "paid"
                 else f'{usd(p["amount"])} processing' if p["status"] == "pending" else "Didn't go through")
        receipt = f' · <a href="{esc(p["receipt"])}" rel="noopener noreferrer" target="_blank">Receipt</a>' if p["receipt"].startswith("https://") and p["status"] == "paid" else ""
        spond = p["id"].startswith("spond_")
        what = ", ".join(filter(None, ("Drop-in" if p["kind"] == "drop_in" else f"{local(p['at']):%B} membership" if on_first and not spond else "", "Paid in Spond" if spond else "")))
        rows.append(line(day(p["at"], True) + (f"<small>{what}</small>" if what else ""), state + receipt) + (manage(p) if manage else ""))
    rest = f'<details><summary>Show {len(rows) - 6} older</summary>{"".join(rows[6:])}</details>' if len(rows) > 6 else ""
    return "".join(rows[:6]) + rest or '<p class="soft">Nothing yet.</p>'


def on_first(p):
    return bool(p["period_end"]) and local(p["period_end"]).day == 1


def class_list(classes):
    """Classes attended, as Spond had them. Newest five first."""
    rows = [line(day(c["at"], True), esc(c["title"])) for c in classes]
    rest = f'<details><summary>Show {len(rows) - 5} older</summary>{"".join(rows[5:])}</details>' if len(rows) > 5 else ""
    return (f'<section class="panel"><div class="head"><h2>Classes</h2><span class="soft">{len(rows)} attended</span></div><div style="margin-top:12px">{"".join(rows[:5])}{rest}</div>'
            f'<p class="soft sm" style="margin-top:12px">From Spond, up to {day(classes[0]["at"], True)}.</p></section>') if classes else ""


RATINGS_LINK = "required maxlength=200 inputmode=url placeholder=hemaratings.com/fighters/details/..."


def ratings_card(p, manage=""):
    """Their longsword ratings, with credit and a link to the source."""
    saved = json.loads(p["hema"])
    def one(r):
        place = f'Rank {int(r["rank"]):,}' + (f', top {r["top"]}%' if r["top"] else "") if r["rank"] else "Not ranked right now"
        return (f'<div><span class="soft sm">{esc(r["label"])}</span><span class="fig">{float(r["rating"]):,.0f}</span><span>{esc(place)}</span>'
                f'<span class="soft sm">{f"Best {float(r['best']):,.0f}. " if r["best"] else ""}Last competed {esc(r["last"])}</span></div>')
    body = "".join(map(one, saved["ratings"])) or '<p class="soft">No longsword rating yet. It shows up here after your first rated tournament.</p>'
    return (f'<section class="panel hema"><div class="head"><h2>Longsword rating</h2><span class="soft sm">{esc(saved["name"])}</span></div><div class="rates">{body}</div>'
            f'<p class="soft sm">From <a href="{fighter_url(p["hema_id"])}" rel="noopener noreferrer" target="_blank">HEMA Ratings</a>, checked {day(saved["at"])}</p>{f"<div style=margin-top:14px>{manage}</div>" if manage else ""}</section>')


def coaching_list(notes, manage=None):
    """Newest three first, with the rest one tap away."""
    def one(n):
        extra = manage(n) if manage else ""
        return f'<article class="note"><p class="soft sm">{day(n["at"], True)}, {esc(n["who"])}{"" if n["shared"] else " · <strong>Admins only</strong>"}</p><p class="text">{esc(n["text"])}</p>{extra}</article>'
    rest = f'<details><summary>Show {len(notes) - 3} older</summary>{"".join(map(one, notes[3:]))}</details>' if len(notes) > 3 else ""
    return "".join(map(one, notes[:3])) + rest


def album_grid(albums, cover, manage=None, link=None, show=4):
    """Newest first, with the rest one tap away. cover and link turn an album into addresses."""
    def one(a):
        picture = f'<img src="{cover(a)}" alt="" loading="lazy">' if a["has_cover"] else '<span class="blank">Photos</span>'
        return f'<div class="album"><a {link(a) if link else f'href="{esc(a["url"])}" rel="noopener noreferrer" target="_blank"'}>{picture}<strong>{esc(a["title"])}</strong></a>{manage(a) if manage else ""}</div>'
    rest = f'<details><summary>Show {len(albums) - show} more</summary><div class="albums">{"".join(map(one, albums[show:]))}</div></details>' if len(albums) > show else ""
    return f'<div class="albums">{"".join(map(one, albums[:show]))}</div>{rest}' if albums else ""


def account(p, payments, csrf, said, waiting, now, ratings=False, notes=(), albums=(), classes=(), invite=None):
    drops = [x for x in payments if x["kind"] == "drop_in" and x["status"] == "paid" and not x["refunded"]]
    status = p["status"]
    member = status in {"active", "past_due", "paused", "ending"}
    end = near(p["period_end"], now) if p["period_end"] else ""
    hello = {"active": f"You're all set. Your next payment is on {end}.", "past_due": "Your last payment needs a quick fix.", "ending": f"You can train until {end}.",
             "paused": "Your payments are paused.", "ended": "Your membership has ended. We'd love to have you back."}.get(status, f"You've paid for {count(len(drops))} so far." if drops else "Your history is here. Set up your membership when you're ready." if invite else "Your account is ready.")
    alert = ""
    if status == "past_due":
        alert = ('<section class="panel alert"><div><h3>Your $60 payment didn\'t go through</h3><p class="soft">This is usually an expired card. You can keep training while you sort it out. Change your card, then try the payment again.</p></div><div class="row">'
                 + button("/account/card", "Change card", csrf, "main") + button("/account/pay-now", "Try payment again", csrf) + "</div></section>")
    face = '<img class="face" src="/account/photo" alt="">' if p["photo"] else ""
    since = f'Member since {local(p["member_since"]):%B %Y}' if p["member_since"] and member else f'Training since {local(p["member_since"] or p["created"]):%B %Y}'
    if member:
        plan = {"active": line("Next payment", end), "past_due": line("Next try", near(p["retry"], now) if p["retry"] else "None scheduled"),
                "paused": line("Payments restart", near(p["resumes"], now) if p["resumes"] else "When you're back"), "ending": line("Membership ends", end)}[status]
        box = f'<h2>Membership</h2><div>{line("Plan", "$60 a month")}{plan}{line("Pays with", esc(p["card"]) or "Not saved")}</div><div class="row">' + button("/account/card", "Change card", csrf)
        box += button("/account/undo", "Keep my membership", csrf, "main") if status == "ending" else '<a class="btn" href="/account/cancel">Cancel membership</a>'
        box += "</div>"
    elif invite:
        box = ""
        alert = f'<section class="panel gap"><h2>Set up your membership</h2><p>{terms(invite[0], now)}</p><p><a class="btn main" href="{esc(invite[1])}">Continue</a></p><p class="soft sm">This is open until {day(invite[0]["expires"])}.</p></section>'
    else:
        box = "<h2>Your next class</h2>" + (f'<p>Your $20 drop-in is ready to pay. You can do it now or when you arrive.</p><p><a class="btn main" href="{esc(waiting)}">Pay $20</a></p>' if waiting else f'<p>Coming again? Tell us which day and we\'ll send your $20 link.</p><p><a class="btn main" href="mailto:{CONTACT}?subject=Drop-in%20class">Message us</a></p>')
        box += f'<p class="soft">Training often? Membership is $60 a month for every class. <a href="mailto:{CONTACT}?subject=Membership">Ask about membership</a></p>'
    todo = "" if p["emergency_name"] and p["emergency_phone"] else '<section class="panel alert"><div><h3>Add an emergency contact</h3><p class="soft">Who should we call if you get hurt? It takes a few seconds.</p></div><a class="btn" href="/account/profile">Add it</a></section>'
    waiver = "" if p["waiver"] else f'<section class="panel gap"><h2>Waiver</h2><p class="soft">Haven\'t signed yet? Everyone needs one before training. We\'ll mark it once we have it.</p><p><a class="btn" href="{SITE}/Waiver/">Open the waiver</a></p></section>'
    rated = "" if not ratings else ratings_card(p) if p["hema_id"] else '<p class="soft sm">Do you compete? <a href="/account/profile#ratings">Show your HEMA Ratings here</a></p>'
    coached = f'<section class="panel"><h2>Coaching notes</h2>{coaching_list(notes)}</section>' if notes else ""
    photos = f'<section class="panel"><h2>Your photos</h2>{album_grid(albums, lambda a: "/account/album?id=" + a["id"])}</section>' if albums else ""
    return page("Your account", (
        f'<div><h1>Welcome, {esc(p["name"].split()[0])}</h1><p class="soft" style="margin-top:8px">{hello}</p></div>{notice(said)}{alert}{todo}'
        f'<div class="two"><div class="col"><div class="pass"><img class="logo" src="{LOGO}" alt="">{tag(status, "Active member" if status == "active" else None)}<div>{face}<span><strong>{esc(p["name"])}</strong><span class="soft">{since}</span></span></div></div>{rated}{coached}{waiver}</div>'
        f'<div class="col">{f"<section class='panel gap'>{box}</section>" if box else ""}<section class="panel"><div class="head"><h2>Payments</h2>{f"<span class=soft>{count(len(drops))}, {usd(sum(x["amount"] for x in drops))}</span>" if drops else ""}</div><div style="margin-top:12px">{payment_lines(payments, on_first=on_first(p))}</div></section>{class_list(classes)}{photos}</div></div>'
        '<p class="soft sm">Tip: open this page on your phone and choose "Add to Home Screen" to keep it one tap away.</p>'), nav=member_nav(csrf, "Account"), home="/account")


def cancel(p, csrf, now):
    text = ("Your membership ends today, and the unpaid $60 won't be charged." if p["status"] == "past_due"
            else f"You can keep training until {near(p['period_end'], now)}. You won't be charged again, and you can change your mind until then.")
    return page("Cancel membership", (f'<h1>Cancel your membership?</h1><section class="panel gap"><p>{text}</p>'
                f'<div class="row"><a class="btn main" href="/account">Keep my membership</a>{button("/account/cancel", "Cancel membership", csrf)}</div></section>'), narrow=True, home="/account", nav=member_nav(csrf))


PHONE = r'maxlength=30 pattern="[0-9+\(\)\. x\-]*" title="Numbers, spaces and + ( ) - only"'


def profile(p, csrf, said, ratings=False):
    token = f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
    photo = '<img class="face" src="/account/photo" alt="Your photo">' if p["photo"] else ""
    linked = f'<p>Linked to <a href="{fighter_url(p["hema_id"])}" rel="noopener noreferrer" target="_blank">{esc(json.loads(p["hema"])["name"])}</a>. We check it about once a week.</p>{button("/account/ratings-remove", "Remove my ratings", csrf)}' if p["hema_id"] else (
        f'<p class="soft">Optional. Find yourself on <a href="https://hemaratings.com/fighters/" rel="noopener noreferrer" target="_blank">hemaratings.com</a>, open your page and copy its address here. Your longsword ratings will show on your account.</p>'
        f'<form class="gap" method="post" action="/account/ratings">{token}{field("link", "Your HEMA Ratings page", extra=RATINGS_LINK)}<button>Link my ratings</button></form>')
    rated = f'<section class="panel gap" id="ratings"><h2>HEMA Ratings</h2>{linked}</section>' if ratings else ""
    return page("Your profile", (
        f'<div><h1>Your profile</h1><p class="soft" style="margin-top:8px">Only you and the club\'s admins can see this.</p></div>{notice(said)}'
        f'<form class="panel gap" method="post" action="/account/profile">{token}{field("name", "Preferred name", p["name"], extra="required maxlength=100 autocomplete=name")}'
        f'{field("phone", "Phone", p["phone"], "tel", PHONE + " autocomplete=tel")}{field("emergency_name", "Emergency contact", p["emergency_name"], extra="maxlength=100")}{field("emergency_phone", "Their phone", p["emergency_phone"], "tel", PHONE)}'
        f'<label class="check"><input type="checkbox" name="reminders" value="1" {"checked" if p["reminders"] else ""}>Email me three days before each payment</label><button class="main">Save</button></form>'
        f'<section class="panel gap"><h2>Photo</h2><p class="soft">Optional. It shows on your membership card.</p>{photo}<form class="gap" method="post" action="/account/photo" enctype="multipart/form-data">{token}<label>Choose a photo<input type="file" name="photo" accept="image/jpeg,image/png,image/webp" required></label><button>Save photo</button></form>'
        f'{button("/account/photo-remove", "Remove photo", csrf) if p["photo"] else ""}</section>{rated}'
        f'<form class="panel gap" method="post" action="/account/email">{token}<h2>Email</h2><p>You sign in with <strong>{esc(p["email"])}</strong>.</p>{field("email", "New email", kind="email", extra="required maxlength=254")}<button>Send a confirmation link</button></form>'), narrow=True, home="/account", nav=member_nav(csrf, "Profile"))


# Club dashboard ------------------------------------------------------------------
def admin_nav(csrf, here=""):
    return tabs((("People", "/club"), ("Albums", "/club/albums"), ("Settings", "/club/settings")), here, "/club/sign-out", csrf)


def admin_sign_in(error=""):
    return page("Club sign-in", ('<h1>Club sign-in</h1>' + warn(error) + '<form class="panel gap" method="post" action="/club/sign-in">'
        + field("email", "Email", kind="email", extra="required maxlength=254 autocomplete=username") + field("password", "Password", kind="password", extra="required maxlength=200 autocomplete=current-password")
        + '<p class="soft sm">Next, we\'ll email you a one-time code.</p><button class="main">Continue</button></form>'), narrow=True)


def warn(error):
    return f'<section class="panel alert" role="alert">{esc(error)}</section>' if error else ""


CODE = field("code", "6-digit code", extra="required maxlength=8 inputmode=numeric autocomplete=one-time-code autofocus")


def admin_code(email, ticket, error=""):
    return page("Check your email", (f'<h1>Check your email</h1>{warn(error)}<form class="panel gap" method="post" action="/club/sign-in"><p>We sent a code to <strong>{esc(email)}</strong>. It works for 10 minutes.</p>'
        f'<input type="hidden" name="ticket" value="{esc(ticket)}"><input type="hidden" name="email" value="{esc(email)}">{CODE}<button class="main">Sign in</button><p class="soft sm"><a href="/club/sign-in">Start again</a></p></form>'), narrow=True)


def confirm_action(what, email, action, fields, ticket, csrf, error="", passphrase=False):
    """Refunds, deletions and similar finish here, with a code from the admin's email."""
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in {**fields, "ticket": ticket, "csrf": csrf}.items())
    phrase = field("passphrase", "Backup passphrase, at least 16 characters", kind="password", extra="required minlength=16 maxlength=200 autocomplete=new-password") if passphrase else ""
    return page("Confirm it's you", (f'<h1>Confirm it\'s you</h1>{warn(error)}<form class="panel gap" method="post" action="{esc(action)}"><p><strong>{esc(what)}</strong></p><p class="soft">We sent a code to {esc(email)}. It works once, for 10 minutes, and only for this.</p>'
        f'{hidden}{phrase}{CODE}<div class="row"><button class="main">Confirm</button><a class="btn" href="/club">Never mind</a></div></form>'), narrow=True, home="/club", nav=admin_nav(csrf))


def admin_setup(name, email, action, error=""):
    return page("Set up your login", (f'<div><h1>Set up your login</h1><p class="soft" style="margin-top:8px">{esc(name)}, {esc(email)}</p></div>{warn(error)}'
        f'<form class="panel gap" method="post" action="{esc(action)}"><h2>Choose a password</h2>'
        + field("password", "At least 12 characters. A few random words work well.", kind="password", extra="required minlength=12 maxlength=200 autocomplete=new-password")
        + '<p class="soft sm">When you sign in, we\'ll also email you a one-time code.</p><button class="main">Finish</button></form>'), narrow=True)


def next_payment(p, now):
    return {"active": near(p["period_end"], now) if p["period_end"] else "", "past_due": "Retrying " + near(p["retry"], now) if p["retry"] else "No more retries",
            "paused": "Restarts " + near(p["resumes"], now) if p["resumes"] else "None while paused", "ending": "Ends " + near(p["period_end"], now) if p["period_end"] else ""}.get(p["status"], "")


def todos(p):
    return [text for text, missing in (("Waiver missing", not p["waiver"]), ("Add to Spond", not p["spond"])) if missing and p["status"] not in {"ended", "none"}]


def dashboard(people, months, waiting, csrf, said, query, pick, now, mail):
    count_of = lambda s: sum(p["status"] == s for p in people)
    failed, active = [p for p in people if p["status"] == "past_due"], [p for p in people if p["status"] == "active"]
    due = sorted((p["period_end"], p["name"]) for p in active if p["period_end"] and p["period_end"] > now)
    this = local(now)
    soon = [x for x in due if (local(x[0]).year, local(x[0]).month) == (this.year, this.month)]
    title = f"{len(failed)} payment{'s need' if len(failed) > 1 else ' needs'} a look" if failed else "Everyone is up to date"
    alerts = "".join(f'<section class="panel alert"><div><h3>{esc(p["name"])}\'s payment was declined</h3><p class="soft">$60 is unpaid. {"The card is tried again on " + day(p["retry"]) + "." if p["retry"] else "Stripe has stopped retrying."} They can keep training until you\'ve talked.</p></div><a class="btn" href="/club/person/{p["id"]}">Review</a></section>' for p in failed)
    if not mail:
        alerts += '<section class="panel alert"><div><h3>Emails are off</h3><p class="soft">Copy links and send them yourself. Members can\'t sign in again until the club\'s Gmail is connected.</p></div></section>'
    top = max(1, *(m["total"] for m in months))
    bars = "".join(f'<div class="{"now" if m is months[-1] else ""}">{usd(m["total"])}<i style="height:{m["total"] / top * 140:.0f}px"></i></div>' for m in months)
    figs = "".join(f'<div><span class="fig">{a}</span><span class="soft">{b}</span></div>' for a, b in (
        (usd(months[-1]["total"]), "collected so far"), (usd(6000 * len(soon)), f"still due in {this:%B}"), (usd(6000 * len(failed)), "unpaid"),
        (len(active) + len(failed), "continuing members"), (count_of("drop_in"), "drop-in fencers"), (months[-1]["drops"], f"drop-ins, {usd(months[-1]['drops'] * 2000)}")))
    links = "".join(f'<div class="line"><div><strong>{esc(l["name"])}</strong><br><span class="soft sm">{esc(l["email"])}, sent {day(l["sent"])}, {"$20 drop-in" if l["kind"] == "drop-in" else "membership"}{", first payment " + day(l["first_payment"]) if l["first_payment"] else ", pays on the 1st" if l["on_first"] else ""}</span></div>'
                    f'<div class="row"><a class="btn" href="/club/link/{l["id"]}">Get link</a>{button("/club/link/" + l["id"] + "/resend", "Resend", csrf) if mail else ""}{button("/club/link/" + l["id"] + "/cancel", "Cancel link", csrf)}</div></div>' for l in waiting) or '<p class="soft" style="margin-top:12px">Nobody is waiting on a link.</p>'
    shown = [p for p in people if (pick == "all" or (todos(p) if pick == "todo" else p["status"] == pick)) and query.lower() in p["name"].lower()]
    sizes = {k: len(people) if k == "all" else sum(bool(todos(p)) for p in people) if k == "todo" else count_of(k) for k, _ in FILTERS}
    filters = "".join(f'<a class="btn" href="/club?show={k}"{" aria-current=true" if k == pick else ""}>{t} {sizes[k]}</a>' for k, t in FILTERS if sizes[k] or k in {"all", pick})
    rows = "".join(f'<tr><td><a href="/club/person/{p["id"]}">{esc(p["name"])}</a></td><td>{tag(p["status"])}</td><td>{next_payment(p, now) or (count(p["drops"]) if p["drops"] else "")}</td><td class="soft">{esc(p["card"])}</td><td>{", ".join(todos(p))}</td></tr>' for p in shown)
    table = f'<table><thead><tr><th>Name</th><th>Status</th><th>Next payment</th><th>Pays with</th><th>To do</th></tr></thead><tbody>{rows}</tbody></table>' if rows else '<p class="soft">No one matches.</p>' if people else '<p class="soft">No one has joined yet. Send your first invite above.</p>'
    return page("Club dashboard", (
        f'<div class="head"><div><h1>{title}</h1><p class="soft" style="margin-top:8px">{day(now, True)}. {"Next payment: " + day(due[0][0]) + "." if due else "No payments coming up."}</p></div><div class="row actions"><a class="btn" href="/club/new/drop-in">Send a drop-in link</a><a class="btn main" href="/club/new/join">Invite someone to join</a></div></div>{notice(said)}{alerts}'
        f'<div class="two"><section class="panel"><h2>This month</h2><div class="figs">{figs}</div></section><section class="panel"><h2>Money collected</h2><div class="bars">{bars}</div><div class="mon">{"".join(f"<span>{m["label"]}</span>" for m in months)}</div></section></div>'
        f'<section class="panel"><h2>Links waiting</h2>{links}</section><section class="panel"><div class="head"><h2>People</h2><form class="row" action="/club"><input name="q" type="search" value="{esc(query)}" placeholder="Search by name" aria-label="Search by name" style="width:200px"><button>Search</button></form></div>'
        f'<div class="row filters" style="margin:16px 0 10px">{filters}</div>{table}</section><div class="row">{button("/club/refresh", "Refresh from Stripe", csrf)}<a class="btn" href="/club/people.csv">Download people</a><a class="btn" href="/club/payments.csv">Download payments</a></div>'), nav=admin_nav(csrf, "People"), home="/club")


ALBUM_FIELDS = ('<p class="soft">In Google Photos, open the album, choose Share, then Create link. Anyone who has that link can open the album.</p>'
                + field("link", "Album link", kind="url", extra='required maxlength=500 placeholder="https://photos.app.goo.gl/..."') + field("title", "Name (leave empty to use the album's name)", extra="maxlength=80"))
club_cover = lambda a: f'/club/albums/{a["id"]}/cover'


def tick_people(people, inside=()):
    """A checkbox for each person. Former members are tucked away unless they're already in."""
    box = lambda p: f'<label class="check"><input type="checkbox" name="p_{p["id"]}" value="1" {"checked" if p["id"] in inside else ""}>{esc(p["name"])}</label>'
    main = [p for p in people if p["status"] != "ended" or p["id"] in inside]
    past = [p for p in people if p not in main]
    return (f'<fieldset><legend>Who was there?</legend><div class="ticks">{"".join(map(box, main)) or "Nobody has joined yet."}</div></fieldset>'
            + (f'<details><summary>Former members</summary><div class="ticks">{"".join(map(box, past))}</div></details>' if past else ""))


def albums(found, inside, people, csrf, said):
    names = {p["id"]: p["name"].split()[0] for p in people}
    def who(a):
        there = sorted(names[p] for p in inside.get(a["id"], ()) if p in names)
        return f'<span class="soft sm">{esc(", ".join(there[:3]) + (f" and {len(there) - 3} more" if len(there) > 3 else "")) or "Nobody yet"}</span>'
    grid = album_grid(found, club_cover, who, lambda a: f'href="/club/albums/{a["id"]}"', 24) or '<p class="soft" style="margin-top:12px">No albums yet. Add your first one here.</p>'
    return page("Photo albums", (f'<div><h1>Photo albums</h1><p class="soft" style="margin-top:8px">Students see only the albums you put them in. Tap an album to change who is in it.</p></div>{notice(said)}'
        f'<div class="two"><section class="panel"><h2>Your albums</h2>{grid}</section><form class="panel gap" method="post" action="/club/albums"><input type="hidden" name="csrf" value="{esc(csrf)}"><h2>Add an album</h2>{ALBUM_FIELDS}{tick_people(people)}<button class="main">Add album</button></form></div>'), nav=admin_nav(csrf, "Albums"), home="/club")


def album(a, inside, people, csrf):
    hidden, base = f'<input type="hidden" name="csrf" value="{esc(csrf)}">', "/club/albums/" + a["id"]
    picture = f'<img class="wide" src="{club_cover(a)}" alt="">' if a["has_cover"] else ""
    return page(a["title"], (f'<h1>{esc(a["title"])}</h1><form class="panel gap" method="post" action="{base}/save">{hidden}{picture}<p><a href="{esc(a["url"])}" rel="noopener noreferrer" target="_blank">Open in Google Photos</a></p>'
        f'{field("title", "Name", a["title"], extra="required maxlength=80")}{tick_people(people, inside)}<div class="row"><button class="main">Save</button><a class="btn" href="/club/albums">Never mind</a></div></form>'
        f'<section class="panel"><details><summary>Remove this album</summary><form class="gap" method="post" action="{base}/delete">{hidden}<p class="soft">This takes it off everyone\'s account. It stays in your Google Photos.</p><button>Remove album</button></form></details></section>'), narrow=True, nav=admin_nav(csrf), home="/club")


def new_link(kind, csrf, name="", email="", limits=("", "")):
    if kind == "join":
        title, text = "Invite someone to join", "They get a personal link to the join page. It works once, only for them, and lasts 14 days."
        extra = ('<label>When they pay<select name="pays"><option value="day">New member</option><option value="first">Current member</option></select></label><p class="soft sm">New members pay $60 when they join, then on that day each month. Current members pay $60 for this month now, then on the 1st.</p>'
                 '<details><summary>Already paid you for now?</summary>' + field("first_payment", "First payment on", kind="date", extra=f'min="{limits[0]}" max="{limits[1]}"') + '<p class="soft sm">Nothing is charged until this day. Then it\'s $60 on that day each month.</p></details>')
    else:
        title, text, extra = "Send a drop-in link", "They pay $20 for one class from their phone. The link works once and lasts 14 days. The first one creates their free account.", ""
    return page(title, f'<h1>{title}</h1><form class="panel gap" method="post" action="/club/new/{kind}"><input type="hidden" name="csrf" value="{esc(csrf)}"><p class="soft">{text}</p>{field("name", "Name", name)}{field("email", "Email", email, "email", "required maxlength=254")}{extra}<button class="main">Create link</button></form>', narrow=True, nav=admin_nav(csrf), home="/club")


def show_link(link, url, csrf, emailed, nonce):
    title = f"{'Drop-in link' if link['kind'] == 'drop-in' else 'Invite'} for {link['name']}"
    status = f"We emailed this to {link['email']}. You can also copy it and text it." if emailed else f"Copy this and send it to {link['name'].split()[0]} yourself."
    return page(title, (f'<h1>{esc(title)}</h1><section class="panel gap"><p>{esc(status)}</p><label>Their personal link<input id="link" readonly value="{esc(url)}"></label><button class="main" id="copy">Copy link</button>'
        f'<p class="soft sm">It works once, until {day(link["expires"])}. Anyone with this link can use it, so only send it to them.</p><p><a href="/club">Back to the dashboard</a></p></section>'), narrow=True, nav=admin_nav(csrf), home="/club",
        script=f'<script nonce="{nonce}">document.getElementById("copy").onclick=async e=>{{const i=document.getElementById("link");i.select();try{{await navigator.clipboard.writeText(i.value);e.target.textContent="Copied"}}catch{{e.target.textContent="Press Ctrl+C to copy"}}}}</script>')


def person(p, payments, csrf, said, now, ratings=False, notes=(), albums=(), every_album=(), classes=()):
    base, status = f'/club/person/{p["id"]}', p["status"]
    drops = sum(x["kind"] == "drop_in" and x["status"] == "paid" and not x["refunded"] for x in payments)
    hidden = f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
    acts = ""
    if status == "past_due":
        acts += button(base + "/waive", "Waive this payment", csrf)
    if status == "paused":
        acts += button(base + "/resume", "Resume payments", csrf, "main")
    if status == "ending":
        acts += button(base + "/undo", "Undo cancellation", csrf)
    if status in {"drop_in", "ended", "none"}:
        acts += f'<a class="btn main" href="/club/new/join?person={p["id"]}">Invite to membership</a><a class="btn" href="/club/new/drop-in?person={p["id"]}">Send drop-in link</a>'
    pause = f'<details><summary>Pause payments</summary><form class="gap" method="post" action="{base}/pause">{hidden}{field("until", "Restart on", kind="date", extra="required")}<button>Pause</button></form></details>' if status == "active" else ""
    stop = f'<details><summary>Cancel membership</summary><form class="gap" method="post" action="{base}/cancel">{hidden}<p class="soft">{"Their membership ends today, and the unpaid $60 is dropped." if status == "past_due" else "They can train until the month they paid for ends, and won't be charged again."}</p><button>Cancel membership</button></form></details>' if status in {"active", "past_due", "paused"} else ""
    since = f'<details><summary>Change their start date</summary><form class="gap" method="post" action="{base}/since">{hidden}{field("since", "Member since", f"{local(p["member_since"]):%Y-%m-%d}" if p["member_since"] else "", "date", "required")}<button>Save date</button></form></details>'
    def refund(x):
        if x["status"] != "paid" or x["refunded"] or x["id"].startswith("spond_"):
            return ""
        return f'<details><summary class="sm soft">Refund {usd(x["amount"])}</summary><form class="gap" method="post" action="{base}/refund">{hidden}<input type="hidden" name="payment" value="{esc(x["id"])}"><p class="soft sm">This sends the money back. It doesn\'t cancel the membership.</p><button>Refund {usd(x["amount"])}</button></form></details>'
    face = f'<img class="face" src="{base}/photo" alt="">' if p["photo"] else ""
    rated = "" if not ratings else ratings_card(p, button(base + "/ratings-remove", "Remove ratings", csrf)) if p["hema_id"] else (
        f'<section class="panel"><details><summary>Link their HEMA Ratings</summary><form class="gap" method="post" action="{base}/ratings">{hidden}<p class="soft">Find them on <a href="https://hemaratings.com/fighters/" rel="noopener noreferrer" target="_blank">hemaratings.com</a>, open their page and copy its address here. They\'ll see their longsword ratings on their account, and can remove them.</p>'
        f'{field("link", "Their HEMA Ratings page", extra=RATINGS_LINK)}<button>Link ratings</button></form></details></section>')
    def manage(n):
        return ('<div class="row">' + (button(base + "/coaching-hide", "Hide from student", csrf, id=n["id"]) if n["shared"] else button(base + "/coaching-share", "Share with student", csrf, id=n["id"]))
                + f'<details><summary class="sm soft">Delete</summary>{button(base + "/coaching-delete", "Delete this note", csrf, id=n["id"])}</details></div>')
    coached = (f'<section class="panel" id="coaching"><h2>Coaching notes</h2><form class="gap" style="margin-top:14px" method="post" action="{base}/coaching">{hidden}<label>New note<textarea name="note" maxlength="2000" required placeholder="What went well, and what to work on next"></textarea></label>'
               f'<div class="row"><button class="main" name="share" value="yes">Share with student</button><button name="share" value="no">Save for admins only</button></div></form>{coaching_list(notes, manage)}</section>')
    remove = lambda a: f'<details><summary class="sm soft">Remove</summary>{button(base + "/album-remove", "Remove album", csrf, id=a["id"])}</details>'
    mine = {a["id"] for a in albums}
    others = "".join(f'<option value="{a["id"]}">{esc(a["title"])}</option>' for a in every_album if a["id"] not in mine)
    pick = f'<details><summary>Choose from your albums</summary><form class="gap" method="post" action="{base}/album">{hidden}<label>Album<select name="album">{others}</select></label><button>Add to their account</button></form></details>' if others else ""
    photos = (f'<section class="panel"><h2>Photo albums</h2>{album_grid(albums, club_cover, remove)}{pick}<details><summary>Add a new Google album</summary><form class="gap" method="post" action="{base}/album">{hidden}'
              + ALBUM_FIELDS + '<button>Add album</button></form></details></section>')
    contact = ", ".join(filter(None, (esc(p["emergency_name"]), call(p["emergency_phone"])))) or "Not added"
    return page(p["name"], (
        f'<div class="head"><div class="row">{face}<div><h1>{esc(p["name"])}</h1><p style="margin-top:8px">{tag(status)}</p></div></div><div class="row actions">{acts}</div></div>{notice(said)}'
        f'<div class="two"><div class="col"><section class="panel"><h2>Details</h2><div style="margin-top:12px">{line("Next payment", next_payment(p, now) or "None")}{line("Pays with", esc(p["card"]) or "Not saved")}{line("Drop-ins paid", drops)}{line("Email", f'<a href="mailto:{esc(p["email"])}">{esc(p["email"])}</a>')}{line("Phone", call(p["phone"]) or "Not added")}{line("Emergency contact", contact)}{line("Member since", day(p["member_since"], True) if p["member_since"] else "Not set")}</div>{since}{pause}{stop}</section>'
        f'<form class="panel gap" method="post" action="{base}/notes">{hidden}<h2>To do and club notes</h2><label class="check"><input type="checkbox" name="waiver" value="1" {"checked" if p["waiver"] else ""}>Waiver done</label><label class="check"><input type="checkbox" name="spond" value="1" {"checked" if p["spond"] else ""}>Added to Spond</label><label>Private notes<textarea name="notes" maxlength="2000">{esc(p["notes"])}</textarea></label><p class="soft sm">Members can\'t see notes.</p><button class="main">Save</button></form></div>'
        f'<div class="col"><section class="panel"><h2>Payments</h2><div style="margin-top:12px">{payment_lines(payments, manage=refund, on_first=on_first(p))}</div></section>{class_list(classes)}'
        f'{coached}{photos}{rated}<section class="panel"><details><summary>Delete this person\'s details</summary><form class="gap" method="post" action="{base}/delete">{hidden}<p class="soft">This ends any membership right away and erases their profile here. Stripe keeps its payment records.</p><button>Delete permanently</button></form></details></section></div></div>'), nav=admin_nav(csrf), home="/club")


def spond(people, waiting, csrf, said, now):
    """Bring in history, then invite. Both steps can be repeated."""
    hidden = f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
    def box(p):
        sent = waiting.get(p["email"].lower())
        return f'<label class="check"><input type="checkbox" name="p_{p["id"]}" value="1" {"" if sent else "checked"}><span>{esc(p["name"])}<br><span class="soft sm">{esc(p["email"])}{", invited " + day(sent["sent"]) if sent else ""}</span></span></label>'
    invite = (f'<form class="panel gap" method="post" action="/club/spond/invite">{hidden}<h2>2. Invite them</h2><p>Each person gets a personal link by email. They pay $60 for {local(now):%B} when they set up, then $60 on the 1st of each month.</p>'
              f'<fieldset><legend>Who should get an invite?</legend><div class="ticks">{"".join(map(box, people))}</div></fieldset><p class="soft sm">Start with two or three people, then come back for the rest. Inviting someone again replaces their old link.</p><button class="main">Send invites</button></form>') if people else ""
    return page("Move from Spond", (f'<div><h1>Move from Spond</h1><p class="soft" style="margin-top:8px">Bring in everyone\'s history, then invite them. Nobody is emailed until you choose.</p></div>{notice(said)}'
        f'<form class="panel gap" method="post" action="/club/spond" enctype="multipart/form-data">{hidden}<h2>1. Bring in history</h2><p class="soft">Use the tidied file made from Spond\'s downloads. Doing this again replaces the Spond history and leaves everything else alone.</p>'
        f'<label>Tidied file<input type="file" name="file" accept=".json,application/json" required></label><button>Bring in history</button></form>{invite}'), narrow=True, nav=admin_nav(csrf), home="/club")


def settings(me, admins, audit, paused, csrf, said, link="", backup=""):
    hidden = f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
    rows = "".join(line(day(a["at"], True) + f", {local(a['at']):%I:%M %p}".replace(" 0", " "), f'{esc(a["who"])}: {esc(a["action"])}') for a in audit) or '<p class="soft">Nothing yet.</p>'
    made = f'<section class="panel good gap"><strong>Send this setup link to them privately. It works once and lasts 24 hours.</strong><input readonly value="{esc(link)}" aria-label="Setup link"></section>' if link else ""
    return page("Settings", (f'<h1>Settings</h1>{notice(said)}{made}<div class="two"><div class="col"><section class="panel gap"><h2>Admins</h2><div>{"".join(line(esc(a["name"]) + (" (you)" if a["id"] == me else ""), esc(a["email"])) + (button("/club/remove-admin", "Remove " + esc(a["name"]), csrf, admin=a["id"]) if a["id"] != me else "") for a in admins)}</div><p class="soft">Every admin can do everything, including refunds.</p>{button("/club/password", "Change my password", csrf)}'
        f'<details><summary>Add an admin</summary><form class="gap" method="post" action="/club/admins">{hidden}{field("name", "Name")}{field("email", "Email", kind="email", extra="required maxlength=254")}<button class="main">Create setup link</button></form></details></section>'
        f'<section class="panel gap"><h2>New payments</h2><p>{"Invites and drop-in links are <strong>paused</strong>. Current members are still charged." if paused else "Invites and drop-in links are working."}</p>{button("/club/links", "Turn links back on" if paused else "Pause all links", csrf, state="on" if paused else "off")}</section>'
        f'<section class="panel gap"><h2>Move from Spond</h2><p class="soft">Bring in past classes, payments and start dates, then invite everyone.</p><p><a class="btn" href="/club/spond">Open</a></p></section>'
        f'<section class="panel gap"><h2>Email</h2><p class="soft">Sends a short message to you, to check that the club\'s email works.</p>{button("/club/test-email", "Send a test email", csrf)}</section>'
        f'<section class="panel gap"><h2>Backup</h2><p class="soft">The server keeps 14 daily copies. {backup}</p><p class="soft">You can also download one. It opens only with the passphrase you choose, and we can\'t recover that for you.</p><details><summary>Download an encrypted backup</summary><form class="gap" method="post" action="/club/backup">{hidden}<button>Download</button></form></details></section>'
        f'<section class="panel gap"><h2>Emergency</h2><p class="soft">Signs out every member and admin, and pauses all links. Use this if you think someone got in.</p><form class="gap" method="post" action="/club/lockdown">{hidden}<button>Sign everyone out</button></form></section></div>'
        f'<section class="panel"><h2>Recent changes</h2><div style="margin-top:12px">{rows}</div></section></div>'), nav=admin_nav(csrf, "Settings"), home="/club")
