"""Longsword ratings from a member's own public HEMA Ratings page.

Members choose to link their page. Only that page is read, about once a week.
Off unless MEMBERSHIP_HEMA_RATINGS is on: get HEMA Ratings' OK before turning it
on for the live site. They have no official feed, and their pages can change.
"""
from html.parser import HTMLParser
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

LINK = re.compile(r"(?:https?://)?(?:www\.)?hemaratings\.com/fighters/details/(\d{1,7})/?(?:[?#]\S*)?", re.I)
SETS = {"1": "Mixed & Men's", "22": "Underrepresented Genders & Women's"}  # Their steel longsword categories.
MAX_BYTES = 4_000_000


class Gone(Exception):
    """HEMA Ratings no longer shows this person, for example because they asked to be hidden."""


def fighter_url(fighter):
    return f"https://hemaratings.com/fighters/details/{int(fighter)}/"


class _Table(HTMLParser):
    """The fighter's name and the rows of tables, with the category each row links to."""
    def __init__(self):
        super().__init__()
        self.name, self.rows, self.row, self.cell, self.heading = "", [], None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == "h2" and not self.name:
            self.heading = True
        elif tag == "tr":
            self.row = {"set": "", "cells": []}
        elif tag == "td" and self.row is not None:
            self.cell = ""
        elif tag == "a" and self.cell is not None:
            found = re.fullmatch(r"/periods/details/\?ratingsetid=(\d+)", dict(attrs).get("href") or "")
            if found:
                self.row["set"] = found[1]

    def handle_endtag(self, tag):
        if tag == "h2":
            self.heading = False
        elif tag == "td" and self.cell is not None and self.row is not None:
            self.row["cells"].append(" ".join(self.cell.split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None

    def handle_data(self, data):
        if self.heading:
            self.name += data
        elif self.cell is not None:
            self.cell += data


def parse(html):
    """{"name", "ratings": [...]}. Raises ValueError if the page doesn't look as expected."""
    page = _Table()
    page.feed(html)
    name = " ".join(page.name.split())[:100]
    if not name or "Ratings" not in html:
        raise ValueError("Unexpected HEMA Ratings page")
    found = {}
    for row in page.rows:
        cells = row["cells"]
        if row["set"] in SETS and row["set"] not in found and len(cells) == 6:
            rating, best = (re.match(r"\d{1,4}(?:\.\d+)?(?![\d.])", cells[i]) for i in (3, 5))
            if not rating:
                continue
            rank, top = re.match(r"\d+", cells[2]), re.search(r"top (\d+(?:\.\d+)?)%", cells[2])
            found[row["set"]] = {"label": SETS[row["set"]], "rating": rating[0], "rank": rank[0] if rank else "", "top": top[1] if top else "",
                                 "best": best[0] if best else "", "last": cells[1][:30]}
    return {"name": name, "ratings": [found[key] for key in SETS if key in found]}


class _Stay(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(fighter):
    request = Request(fighter_url(fighter), headers={"User-Agent": "Mozilla/5.0 (compatible; club-member-card)", "Accept": "text/html"})
    try:
        with build_opener(_Stay).open(request, timeout=10) as reply:
            data = reply.read(MAX_BYTES + 1)
    except HTTPError as error:
        # Missing people are redirected to an error page.
        if error.code in {404, 410} or "/error/notfound" in (error.headers.get("Location") or "").lower():
            raise Gone from None
        raise
    if len(data) > MAX_BYTES:
        raise ValueError("HEMA Ratings page is too big")
    return parse(data.decode("utf-8"))
