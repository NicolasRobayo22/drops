"""Riftbound drop watcher. Sends phone alerts through ntfy. Standard library only."""
import json, os, re, sys, time, datetime as dt, urllib.request
from html import unescape

SITEMAP = "https://merch.riotgames.com/sitemap.xml"
NEWS = "https://playriftbound.com/en-us/news/announcements/"
STATE = "state.json"
# Announced sign-up windows (UTC). Add new ones as Riot announces them.
WINDOWS = [("Legacy display drawing (NA/Europe)", "2027-01-06T17:00", "2027-01-08T17:00",
            NEWS + "january-merch-store-update")]

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal drop alert)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def notify(title, body, url, priority="high"):
    """Send to Discord and/or ntfy, whichever is set up. Fails only if all fail."""
    sends = []
    hook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if hook:
        data = {"content": f"@everyone **{title}**\n{body}\n<{url}>"[:1900],
                "allowed_mentions": {"parse": ["everyone"]}}
        sends.append(("Discord", urllib.request.Request(hook, data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "drop-alerts/1.0"})))
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic:
        sends.append(("ntfy", urllib.request.Request("https://ntfy.sh/" + topic, data=body.encode(),
            headers={"Title": title, "Click": url, "Priority": priority})))
    sent = 0
    for label, req in sends:
        try:
            urllib.request.urlopen(req, timeout=30).close()
            sent += 1
        except OSError as e:
            print(label, "alert failed:", e)
    if not sent:
        raise OSError("no alert could be sent")
    time.sleep(1)  # stay under Discord's rate limit

EVENTS = []  # alerts sent this run, shown in the app

def alert(title, body, url, priority="high"):
    notify(title, body, url, priority)
    at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    EVENTS.append({"title": title, "body": body, "url": url, "at": at})

STORE = "https://merch.riotgames.com/en-us/"
# Known product pages, so tracking works even if discovery finds nothing
SEEDS = {STORE + "product/riftbound-" + s + "/" for s in (
    "radiance-booster-display", "vendetta-booster-display", "spiritforged-booster-display",
    "unleashed-vi-playmat", "proving-grounds", "vendetta-zed-shen-showdown")}
LINK = re.compile(r"product(?:/|\\/|\\u002F)(riftbound-[a-z0-9-]+)", re.I)

def discover():
    """Product pages listed by the store's sitemap or listing pages."""
    found, todo, seen = set(), [SITEMAP, STORE + "category/riftbound/", STORE + "shop-all/?sort=dateDesc"], set()
    while todo and len(seen) < 25:
        url = todo.pop(0)
        seen.add(url)
        try:
            text = fetch(url)
        except (OSError, ValueError) as e:
            print("read failed:", url, e)
            continue
        found |= {STORE + "product/" + slug.lower() + "/" for slug in LINK.findall(text)}
        locs = [x.replace("&amp;", "&") for x in re.findall(r"<loc>\s*(.*?)\s*</loc>", text)]
        more = [x for x in locs if ("sitemap" in x or ".xml" in x) and x not in seen]
        todo = more + todo
        print(f"looked at {url}: {len(text)} characters, {len(locs)} entries, sample {locs[:3]}")
    return found

def news_urls():
    html = fetch(NEWS)
    slugs = re.findall(r"/en-us/news/announcements/([a-z0-9][a-z0-9-]+)", html)
    return list(dict.fromkeys(NEWS + s for s in slugs))  # page order

# Riot embeds the main product as "product":{"name":...,"availability":"inStock"}
# (quotes are backslash-escaped in the page). Menus and related items use other shapes.
MAIN = re.compile(r'''\\?"product\\?":\{\\?"name\\?":.{0,600}?\\?"availability\\?":\\?"([A-Za-z_]+)''', re.S)

def stock(html):
    """'in', 'out' or 'unknown', read from the main product only."""
    found = MAIN.search(html)
    value = found.group(1).lower().replace("_", "") if found else ""
    if value in ("instock", "preorder", "backorder"):
        return "in"
    return "out" if value in ("outofstock", "soldout") else "unknown"

def details(html, url):
    """Name, picture and price of the main product, for the app's cards."""
    q = r'''\\?"'''  # a quote, escaped or not
    slug = re.escape(url.rstrip("/").split("/")[-1])
    text = r'''((?:(?!\\?")[^\n]){1,200}?)'''
    out = {}
    title = re.search(q+"title"+q+":"+q+text+q+","+q+"trackingTitle"+q+".{0,300}?"+q+"slug"+q+":"+q+slug+q, html, re.S)
    image = re.search(q+"slug"+q+":"+q+slug+q+".{0,900}?"+q+"assets"+q+r":\[\{"+q+"src"+q+":"+q+r"(https://cdn[^\"\\]+)", html, re.S)
    price = re.search(q+"product"+q+r":\{"+q+"name"+q+".{0,300}?"+q+"amount"+q+r":([0-9.]+)", html, re.S)
    # The date must belong to this product, so no other createdAt may sit in between
    created = re.search(q+"createdAt"+q+":"+q+r"(\d{4}-\d\d-\d\d)(?:(?!createdAt).){0,700}?"+q+"slug"+q+":"+q+slug+q, html, re.S)
    if created:
        out["created"] = created.group(1)
    if title:
        out["name"] = title.group(1).replace("Riftbound: League of Legends TCG", "").strip(" -")
    if image:
        out["image"] = image.group(1)
    if price:
        out["price"] = float(price.group(1))
    return out

MONTHS = "January February March April May June July August September October November December".split()
M = "(" + "|".join(MONTHS) + ")"
CLOCK = r"(\d{1,2}):(\d\d)\s*([AP])\.?M\.?\s*(?:PT\b|PST|PDT|Pacific)"
SIGNUP = re.compile(r"Sign[- ]?Up Window\s*:?\s*" + M + r"\s+(\d{1,2})\s*(?:-|–|—|to)\s*(?:" + M + r"\s+)?(\d{1,2}),?\s*(?:at\s+)?" + CLOCK, re.I)
PICKS = re.compile(r"Selection Begins\s*:?\s*" + M + r"\s+(\d{1,2}),?\s*(?:at\s+)?(?:approximately\s+)?" + CLOCK, re.I)

def drawing_dates(page, published):
    """Sign-up window and selection start, in UTC, from Riot's usual wording."""
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", page)).replace("*", ""))
    base = dt.date.fromisoformat(published) if published else dt.date.today()

    def utc(month, day, hour, minute, half):
        m = MONTHS.index(month.title()) + 1
        year = base.year + (m < base.month)  # a December post about January
        local = dt.datetime(year, m, int(day), int(hour) % 12 + (12 if half.upper() == "P" else 0), int(minute))
        try:
            from zoneinfo import ZoneInfo
            zoned = local.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        except (ImportError, KeyError):
            zoned = local.replace(tzinfo=dt.timezone(dt.timedelta(hours=-8)))
        return zoned.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M")

    out = {}
    try:
        found = SIGNUP.search(text)
        if found:
            m1, d1, m2, d2, *clock = found.groups()
            out["window"] = [utc(m1, d1, *clock), utc(m2 or m1, d2, *clock)]
        found = PICKS.search(text)
        if found:
            out["picks"] = utc(*found.groups())
    except ValueError:
        return {}
    return out

def article(url):
    """Headline and, when the page states one, the publish date."""
    page = fetch(url)
    out = {"url": url, "title": name(url), "date": ""}
    title = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', page)
    if title:
        out["title"] = unescape(title.group(1)).split(" | ")[0].strip()
    date = re.search(r'(?:"datePublished"\s*:\s*"|"publishedAt\\?"\s*:\s*\\?"|article:published_time"\s+content="|<time[^>]+datetime=")(\d{4}-\d\d-\d\d)', page)
    date = date or re.search(r"(20\d\d-\d\d-\d\d)T\d\d:\d\d:\d\d\.\d{3}Z", page)  # header stamp
    if date:
        out["date"] = date.group(1)
    out.update(drawing_dates(page, out["date"]))
    if "window" not in out and re.search(r"sign[- ]?up window", page, re.I):
        out["unread"] = True
    return out

def latest(listed, cache):
    """Newest articles for the app. Each page is read once, then remembered."""
    for u in listed[:40]:  # the news page is not strictly newest first
        if u not in cache:
            try:
                cache[u] = article(u)
            except (OSError, ValueError) as e:
                print("article failed:", u, e)
    items = [cache[u] for u in listed[:40] if u in cache]
    return sorted(items, key=lambda a: a["date"], reverse=True)[:12]

def name(url):
    return url.rstrip("/").split("/")[-1].replace("-", " ").title()

def main():
    EVENTS.clear()
    try:
        with open(STATE) as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    first = not state
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        notify("Test alert", "You started this run yourself. Alerts are working.", NEWS)
    now = dt.datetime.now(dt.timezone.utc)
    problems = []

    try:
        listed = news_urls()
        urls = set(listed)
        if not urls:
            raise ValueError("no articles found")
        if "news" in state:
            for u in sorted(urls - set(state["news"])):
                alert("New Riftbound announcement", name(u), u)
        state["news"] = sorted(urls | set(state.get("news", [])))
        state["articles"] = latest(listed, state.setdefault("article_info2", {}))
        state.pop("article_info", None)
        print("posts on the news page:", len(listed))
        for a in state["article_info2"].values():
            if "window" in a or "picks" in a or a.get("unread"):
                print("drawing dates:", a["title"], a.get("window"), a.get("picks"), "UNREAD" if a.get("unread") else "")
        print("news:", [(a["date"], a["title"]) for a in state["articles"]])
    except (OSError, ValueError) as e:
        problems.append(f"Riot news: {e}")

    try:
        listed = discover()
        had_listing = state.get("listing", False)
        if not listed:
            problems.append("Riot store: cannot find new products, only checking known ones")
        state["listing"] = had_listing or bool(listed)
        urls = SEEDS | listed | set(state.get("products", {}))
        known = state.get("products")
        products = dict(known or {})
        unknown = 0
        for u in sorted(urls):
            try:
                page = fetch(u)
                s = stock(page)
                info = details(page, u)
                if info:
                    state.setdefault("info", {})[u] = info
            except OSError:
                s = "unknown"
            unknown += s == "unknown"
            print(s, u)
            old = products.get(u)
            if had_listing and old is None:
                alert("New on Riot store", f"{name(u)} (stock: {s})", u, "urgent")
            elif s == "in" and old in ("out", "unknown"):
                alert("IN STOCK at Riot", name(u), u, "urgent")
            # A failed read must not erase the last real status
            products[u] = old if s == "unknown" and old else s
            time.sleep(1)
        state["products"] = products
        if unknown > len(urls) / 2:
            problems.append(f"Riot store: stock unreadable on {unknown} of {len(urls)} pages")
    except (OSError, ValueError) as e:
        problems.append(f"Riot store: {e}")

    # Drawing dates read from Riot's posts are added to the built-in ones
    windows, picks = [list(w) for w in WINDOWS], {}
    known = state.get("known_windows", [w[1] for w in WINDOWS])
    for a in state.get("article_info2", {}).values():
        if a.get("unread"):
            if a["url"] not in state.setdefault("unread", []):
                alert("Check this drawing post", "I could not read its dates", a["url"])
                state["unread"].append(a["url"])
        if "window" not in a:
            continue
        start, end = a["window"]
        if a.get("picks"):
            picks[a["picks"]] = [a["picks"], a["title"], a["url"]]
        if start not in [w[1] for w in windows]:
            windows.append([a["title"], start, end, a["url"]])
            if start not in known and end > now.strftime("%Y-%m-%dT%H:%M"):
                alert("New drawing date added", a["title"], a["url"])
    windows.sort(key=lambda w: w[1])
    state["known_windows"] = sorted(set(known) | {w[1] for w in windows})
    state["picks"] = sorted(picks.values())

    sent = state.setdefault("reminded", [])
    for label, start, end, url in windows:
        a, b = (dt.datetime.fromisoformat(x).replace(tzinfo=dt.timezone.utc) for x in (start, end))
        for key, due, msg in (("soon", a - dt.timedelta(days=1), "Opens within 24 hours"),
                              ("open", a, "Sign-up is OPEN"),
                              ("last", b - dt.timedelta(hours=6), "Closes within 6 hours")):
            tag = f"{label}:{key}"
            if due <= now < (a if key == "soon" else b) and tag not in sent:
                alert(msg, label, url, "urgent")
                sent.append(tag)

    today = "v2 " + now.date().isoformat()
    if problems and state.get("warned") != today:
        notify("Watcher problem", "\n".join(problems), NEWS)
        state["warned"] = today
    week = "v3-%d-%d" % now.isocalendar()[:2]
    if first or state.get("week") != week:
        count = len(state.get("products", {}))
        notify("Watcher is running", f"Tracking {count} Riot products. Problems: {len(problems)}",
               NEWS, "default")
        state["week"] = week

    state["events"] = (EVENTS[::-1] + state.get("events", []))[:30]
    state.update(checked=now.isoformat(timespec="seconds"), problems=problems, windows=windows)
    with open(STATE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    print("\n".join(problems) or "OK", file=sys.stderr)

if __name__ == "__main__":
    main()
