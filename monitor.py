"""Riftbound drop watcher. Sends phone alerts through ntfy. Standard library only."""
import hashlib, io, json, os, re, subprocess, sys, tempfile, time, unicodedata, datetime as dt, urllib.request, urllib.error
from html import unescape

SITEMAP = "https://merch.riotgames.com/sitemap.xml"
NEWS = "https://playriftbound.com/en-us/news/announcements/"
STATE = "state.json"
RULES = "https://playriftbound.com/en-us/news/rules-and-releases/"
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
            headers={"Title": title, "Click": url, "Priority": priority,
                     **({"Tags": "rotating_light"} if priority == "urgent" else {})})))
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

# Which products get a loud alert. Edit watchlist.txt to change it.
MUST_HAVE = ["booster display", "bundle", "collection", "box set", "vault", "t1", "worlds",
             "signature", "edition", "-playmat", "-sleeves"]

def watchlist():
    try:
        with open("watchlist.txt", encoding="utf-8-sig") as f:
            return [x.strip().lower() for x in f if x.strip() and not x.startswith("#")]
    except FileNotFoundError:
        return MUST_HAVE

def wanted(url, words):
    """True if the product's name has a listed word and no muted one."""
    text = url.rstrip("/").split("/")[-1].replace("-", " ").lower()
    has = lambda w: re.search(r"\b" + re.escape(w.replace("-", " ").strip()) + r"\b", text)
    if any(has(w[1:]) for w in words if w.startswith("-") and w[1:].strip()):
        return False
    return any(has(w) for w in words if not w.startswith("-"))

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
    # What is being drawn: "...sign up to be selected to purchase one Legacy Booster Display."
    found = re.search(r"selected to (?:purchase|buy) (?:one |an? |the )?([^.!]{3,90}?)(?: from the [^.!]*)?[.!]", text, re.I)
    if "window" in out and found:
        out["item"] = re.sub(r"\s+", " ", found.group(1)).strip()
        if re.search(r"North America and Europe", text):
            out["region"] = "North America and Europe"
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

# Store events near a point, from the list behind playriftbound.com/events.
# Midtown Manhattan by default. To move it, change these three numbers.
LAT, LNG, MILES = 40.7549, -73.9840, 15
SITE = "https://playriftbound.com"
# Riot only runs queries it knows, by id. If the id changes it is looked up again.
EVENT_QUERY = "868030f676276bec926c740aada7129713d4097f6e2dd7c3a0451c4fb43852eb"

def gql(query_id, variables):
    body = {"operationName": "CompeteTournamentSearch", "variables": variables,
            "extensions": {"persistedQuery": {"version": 1, "sha256Hash": query_id}}}
    req = urllib.request.Request(SITE + "/api/gql", data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (personal event list)",
        "apollographql-client-name": "personal-drop-alerts", "apollographql-client-version": "1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read()
    except urllib.error.HTTPError as e:
        text = e.read()
        if b"PERSISTED_QUERY" not in text:
            raise
    reply = json.loads(text)
    if "PERSISTED_QUERY" in json.dumps(reply.get("errors", "")):
        raise LookupError("event query id changed")
    if reply.get("errors") or not reply.get("data"):
        raise ValueError(str(reply.get("errors"))[:200])
    return reply["data"]["competeTournamentSearch"]

def find_query_id():
    """Read the current query id from the events page's own scripts."""
    chunks = list(dict.fromkeys(re.findall(r'src="([^"]*/_next/static/chunks/[^"]+\.js)"', fetch(SITE + "/en-us/events/"))))
    if not chunks:
        raise ValueError("events page has no scripts")
    base = SITE if chunks[0].startswith("/") else ""
    root = base + chunks[0].split("static/chunks/")[0]
    module, lazy = None, {}
    for c in chunks:
        text = fetch(base + c)
        found = re.search(r"generatePersistedQueryIdsFromManifest\)\(\{loadManifest:\(\)=>\w+\.A\((\d+)\)", text)
        module = module or (found and found.group(1))
        lazy.update(re.findall(r'(?<![\w$])(\d+),\w+=>\{\w+\.v\(\w+=>Promise\.all\(\["(static/chunks/[^"]+\.js)"', text))
        if module in lazy:
            found = re.search(r'"id":"([0-9a-f]{64})","name":"CompeteTournamentSearch"', fetch(root + lazy[module]))
            if found:
                return found.group(1)
            break
    raise ValueError("event query id not found")

def parse_event(node):
    t, store = node.get("tournament") or {}, node.get("organizer") or {}
    if not (t.get("id") and t.get("name") and t.get("startsAt")):
        return None
    config = t.get("config") or {}
    joined = [c.get("count") for c in t.get("registrantCounts") or [] if c.get("status") == "REGISTERED"]
    kind = config.get("tournamentType") or ""
    if re.search(r"learn\s*(?:to|2)\s*play", t["name"], re.I):
        kind = "LEARN_TO_PLAY"  # some stores only say so in the title
    return {"id": t["id"], "name": t["name"], "start": t["startsAt"],
            "kind": kind,
            "store": store.get("name") or "",
            "address": (t.get("tournamentLocation") or {}).get("formattedAddress") or "",
            "seats": config.get("participantCapacity"), "joined": joined[0] if joined else None,
            "url": f"{SITE}/en-us/events/{t['id']}"}

def events(state, now):
    """The next 30 days of events, soonest first."""
    variables = {"sport": "rb", "first": 100, "sortBy": {"rb": "DATE"}, "filter": {"rb": {
        "coords": {"latitude": LAT, "longitude": LNG}, "distanceMeters": int(MILES * 1609),
        "startDate": now.strftime("%Y-%m-%dT%H:%M:%SZ")}}}
    query_id = state.get("event_query", EVENT_QUERY)
    until = (now + dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    found = []
    for _ in range(5):
        try:
            page = gql(query_id, variables)
        except LookupError:
            query_id = state["event_query"] = find_query_id()
            page = gql(query_id, variables)
        found += [e for e in (parse_event(x["node"]) for x in page["edges"]) if e]
        if not page["pageInfo"]["hasNextPage"] or (found and found[-1]["start"] > until):
            break
        variables["after"] = page["pageInfo"]["endCursor"]
    return sorted((e for e in found if e["start"] <= until), key=lambda e: e["start"])[:300]

def rule_urls(listed):
    """Rules posts: the rules section, plus rules announcements."""
    slugs = re.findall(r"/en-us/news/rules-and-releases/([a-z0-9][a-z0-9-]+)", fetch(RULES))
    urls = [RULES + s for s in slugs]
    urls += [u for u in listed if re.search(r"rules|errata|ban", u.split("/")[-1])]
    return list(dict.fromkeys(urls))

# Official Regionals and Continentals are read from Riot's organized play posts
PLAY = "https://playriftbound.com/en-us/news/organizedplay/"
PLAY_POSTS = [PLAY + "riftbound-2027-premier-play/", PLAY + "riftbound-premier-play-early-2027-events/"]
MON = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
DAYS = re.compile(r"\b" + MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\s*(?:-|–|—|to)\s*(?:" + MON + r"\s+)?(\d{1,2}),?\s*(20\d\d)", re.I)

def tournaments_in(page):
    """Schedule rows: dates, venue and city, ending in a tag like #RBRPhiladelphia."""
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", page)))
    found, last = {}, 0
    for tag in re.finditer(r"#RB([RC])([A-Z][A-Za-z]+)", text):
        row, last = text[max(last, tag.start() - 250):tag.start()], tag.end()
        days = list(DAYS.finditer(row))
        if not days:
            continue
        month, first, month2, end, year = days[-1].groups()
        short = [x[:3].lower() for x in MONTHS]
        try:
            start = dt.date(int(year), short.index(month.lower()) + 1, int(first)).isoformat()
            stop = dt.date(int(year), short.index((month2 or month).lower()) + 1, int(end)).isoformat()
        except ValueError:
            continue
        kind = "Regional" if tag.group(1) == "R" else "Continental"
        city = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tag.group(2))
        found[kind + " " + city] = {"name": f"Riftbound {kind} {city}", "start": start, "end": stop,
                                    "us": bool(re.search(r"\bUSA\b|United States", row[days[-1].start():]))}
    return found

def official(state, listed, now):
    """Every announced Regional and Continental that has not ended. Newer posts win."""
    try:
        slugs = re.findall(r"/en-us/news/organizedplay/([a-z0-9][a-z0-9-]+)", fetch(PLAY))
    except OSError as e:
        print("read failed:", PLAY, e)
        slugs = []
    urls = [PLAY + s + "/" for s in slugs][:30] + PLAY_POSTS
    urls += [u for u in listed if re.search(r"premier|regional|continental", u.split("/")[-1])]
    cache = state.setdefault("play_posts", {})
    for u in dict.fromkeys(x.rstrip("/") for x in urls):
        if u not in cache:
            try:
                page = fetch(u)
                stamp = re.search(r"(20\d\d-\d\d-\d\d)T\d\d:\d\d:\d\d", page)
                cache[u] = {"date": stamp.group(1) if stamp else "", "found": tournaments_in(page)}
            except (OSError, ValueError) as e:
                print("article failed:", u, e)
    merged = {}
    for u, post in sorted(cache.items(), key=lambda x: x[1]["date"]):
        for key, t in post["found"].items():
            merged[key] = dict(t, url=u)
    today = (now - dt.timedelta(days=1)).date().isoformat()
    return sorted((t for t in merged.values() if t["end"] >= today), key=lambda t: t["start"])

# Set release and Pre-Rift dates, read from Riot's roadmap and product posts
ANNOUNCE = "https://playriftbound.com/en-us/news/announcements/"
SCHEDULES = [ANNOUNCE + "august-2026-roadmap/", ANNOUNCE + "products-and-sets-into-2027/"]

def set_dates(page):
    """Reads '22-28th - Legacy Pre-Rift events' under a month, or 'Release: April 30, 2027' under a set."""
    html = re.sub(r"<(?:/p|/li|/h\d|/div|/tr|br\s*/?|li|p|h\d)\b[^>]*>", "\n", page)
    lines = unescape(re.sub(r"<[^>]*>", "", html)).split("\n")
    out, month, year, current = [], 0, 0, ""
    short = [x[:3].lower() for x in MONTHS]
    for line in lines:
        line = line.strip(" \t\r*•-–—")
        if len(line) > 160 or not line:
            continue
        head = re.fullmatch(M + r"(?:\s+(20\d\d))?", line, re.I)
        named = re.match(r"Set \d+\s*:\s*([^:·|]{3,40})", line)
        item = re.match(r"(\d{1,2})(?:st|nd|rd|th)?(?:\s*[-–—]\s*(\d{1,2}))?(?:st|nd|rd|th)\s*[-–—:]\s*(.+)$", line)
        dated = re.match(r"(Pre-Rift|Release)(?: date)?\s*:\s*" + MON + r"\s+(\d{1,2})(?:\s*[-–—]\s*(\d{1,2}))?,?\s*(20\d\d)", line, re.I)
        try:
            if re.fullmatch(r"20\d\d", line):
                year, month = int(line), 0
            elif head:
                month = short.index(head.group(1)[:3].lower()) + 1
                year = int(head.group(2) or year)
            elif named:
                current = named.group(1).strip()
            elif item and month and year:
                first, last, what = item.groups()
                found = re.match(r"(.+?)\s+(Pre-Rift|launch|release)", what, re.I)
                if found:
                    kind = "Pre-Rift" if found.group(2).lower() == "pre-rift" else "release"
                    out.append((f"{found.group(1)} {kind}", dt.date(year, month, int(first)).isoformat(),
                                dt.date(year, month, int(last or first)).isoformat()))
            elif dated and current:
                kind, mon, first, last, y = dated.groups()
                m = short.index(mon.lower()) + 1
                kind = "Pre-Rift" if kind.lower() == "pre-rift" else "release"
                out.append((f"{current} {kind}", dt.date(int(y), m, int(first)).isoformat(),
                            dt.date(int(y), m, int(last or first)).isoformat()))
        except ValueError:
            continue
    return out

def coming(state, listed, now):
    """Upcoming set dates. When Riot's pages disagree, both dates are kept and marked."""
    urls = state.get("schedule_urls", []) + SCHEDULES
    urls += [u for u in listed if re.search(r"roadmap|products|sets-into|pre-rift", u.split("/")[-1])]
    urls = list(dict.fromkeys(u.rstrip("/") + "/" for u in urls))[-8:]
    state["schedule_urls"] = urls
    cache = state.setdefault("schedules", {})
    for u in urls:
        try:
            found = set_dates(fetch(u))  # read every time: Riot edits these in place
            if found:
                cache[u] = found
            print("dates in", u, len(found))
        except (OSError, ValueError) as e:
            print("article failed:", u, e)
    merged = {}
    for u, found in cache.items():
        for name_, start, end in found:
            merged.setdefault(name_, {}).setdefault((start, end), u)
    # A date that is really another product's (Proving Grounds listed under a set) is not a disagreement
    for n, options in merged.items():
        for when in list(options):
            if len(options) > 1 and any(m != n and m.endswith("release") and list(o) == [when] for m, o in merged.items()):
                del options[when]
    today = (now - dt.timedelta(days=1)).date().isoformat()
    return sorted(({"name": n, "start": start, "end": end, "url": u, "disputed": len(options) > 1}
                   for n, options in merged.items() for (start, end), u in options.items() if end >= today),
                  key=lambda x: (x["start"], x["name"]))

HUB = "https://playriftbound.com/en-us/rules-hub/"

def pdf_text(url):
    """Text of a PDF. The reader library is installed only when a new rule book appears."""
    try:
        import pypdf
    except ImportError:
        folder = tempfile.mkdtemp()
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--break-system-packages",
                        "--target", folder, "pypdf==6.21.4"], check=True, timeout=180)
        sys.path.insert(0, folder)
        import pypdf
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (personal drop alert)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        reader = pypdf.PdfReader(io.BytesIO(r.read()))
    return " ".join(page.extract_text() or "" for page in reader.pages)

def keywords(text):
    """Keyword name -> rule number, fingerprint of its rules, and a short official excerpt."""
    text = " ".join(unicodedata.normalize("NFKC", text).split())
    heads = list(re.finditer(r"\b(8\d\d)\.1\. ?([A-Z][A-Za-z'’-]*(?: [A-Z][A-Za-z'’-]*)?) is (?:an? )", text))
    found = {}
    for i, m in enumerate(heads):
        body = text[m.start():heads[i + 1].start() if i + 1 < len(heads) else m.start() + 3000]
        body = re.split(r"\b%d\. " % (int(m[1]) + 1), body)[0]
        # Rule numbers are removed so that renumbering alone does not count as a change
        plain = re.sub(r"\b\d{3}(?:\.\w+)*\.?", "", body)
        short = re.search(r"(?:[Ff]unctionally short for|is short for)[^.]{0,200}\.", body)
        found[m[2]] = {"rule": int(m[1]), "hash": hashlib.sha1("".join(plain.split()).encode()).hexdigest()[:12],
                       "text": short[0] if short else ""}
    return found

def glossary(state):
    links = sorted(set(re.findall(r"https://cmsassets\.rgpub\.io/sanity/files/[\w./-]+?\.pdf", fetch(HUB))))
    if not links:
        raise ValueError("no rule book link on the Rules Hub")
    old = state.get("glossary", {})
    if old.get("links") == links:
        return
    for url in links:
        text = pdf_text(url)
        if "Core Rules" in text[:500]:
            break
    else:
        raise ValueError("Core Rules PDF not found")
    found = keywords(text)
    if len(found) < 20:
        raise ValueError(f"only {len(found)} keywords could be read")
    stamp = re.search(r"Last Updated: ?(\d{4}-\d\d-\d\d)", text[:1000], re.I)
    date = stamp[1] if stamp else dt.date.today().isoformat()
    before = old.get("keywords")
    if before:
        for word, info in found.items():
            was = before.get(word)
            if was is None:
                info["new"] = date
                alert("Riftbound rules update: new keyword", word, url, "default")
            elif was["hash"] != info["hash"]:
                info["changed"] = date
                alert("Riftbound rules update: keyword changed", word, url, "default")
            else:
                info.update({k: was[k] for k in ("new", "changed") if k in was})
    state["glossary"] = {"links": links, "url": url, "date": date, "keywords": found}
    print("glossary:", len(found), "keywords, rules dated", date, ":", ", ".join(found))

def main():
    EVENTS.clear()
    try:
        with open(STATE) as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    first = not state
    # The outside timer also starts runs this way, so only your own starts send a test
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and os.environ.get("RUN_SOURCE") != "timer":
        notify("Test alert", "You started this run yourself. Alerts are working.", NEWS)
    now = dt.datetime.now(dt.timezone.utc)
    problems = []
    listed = []

    try:
        listed = news_urls()
        urls = set(listed)
        if not urls:
            raise ValueError("no articles found")
        if "news" in state:
            for u in sorted(urls - set(state["news"])):
                alert("New Riftbound announcement", name(u), u)
        state["news"] = sorted(urls | set(state.get("news", [])))
        state["articles"] = latest(listed, state.setdefault("article_info3", {}))
        state.pop("article_info", None)
        state.pop("article_info2", None)
        print("posts on the news page:", len(listed))
        for a in state["article_info3"].values():
            if "window" in a or "picks" in a or a.get("unread"):
                print("drawing dates:", a["title"], a.get("window"), a.get("picks"), "UNREAD" if a.get("unread") else "")
        print("news:", [(a["date"], a["title"]) for a in state["articles"]])
    except (OSError, ValueError) as e:
        problems.append(f"Riot news: {e}")

    try:
        rules = rule_urls(listed)
        if not rules:
            raise ValueError("no rules posts found")
        if "rule_posts" in state:
            for u in sorted(set(rules) - set(state["rule_posts"])):
                # Announcements already sent above are not sent twice
                if u.startswith(RULES):
                    alert("Riftbound rules update", name(u), u)
        state["rule_posts"] = sorted(set(rules) | set(state.get("rule_posts", [])))
        cache = state.setdefault("rule_info", {})
        for u in rules[:30]:
            if u not in cache:
                try:
                    a = article(u)
                    cache[u] = {k: a[k] for k in ("url", "title", "date")}
                except (OSError, ValueError) as e:
                    print("article failed:", u, e)
        state["rules"] = sorted((cache[u] for u in rules[:30] if u in cache),
                                key=lambda a: a["date"], reverse=True)[:8]
        print("rules:", [(a["date"], a["title"]) for a in state["rules"]])
    except (OSError, ValueError) as e:
        problems.append(f"Riot rules: {e}")

    try:
        glossary(state)
    except Exception as e:  # a problem with the rule book must not stop the other checks
        problems.append(f"Riot glossary: {e}")

    try:
        big = official(state, listed, now)
        if not big:
            raise ValueError("no official tournaments found in Riot's posts")
        if "seen_big" in state:
            for t in big:
                if t["name"] not in state["seen_big"]:
                    alert("New official tournament", f"{t['name']}, starts {t['start']}", t["url"])
        state["seen_big"] = sorted({t["name"] for t in big} | set(state.get("seen_big", [])))
        state["official"] = big
        print("official tournaments:", [(t["start"], t["name"], "US" if t["us"] else "") for t in big])
    except (OSError, ValueError) as e:
        problems.append(f"Riot tournaments: {e}")

    try:
        dates = coming(state, listed, now)
        if not dates:
            raise ValueError("no set dates found in Riot's posts")
        state["coming"] = dates
        print("coming up:", [(d["start"], d["name"], "DISPUTED" if d["disputed"] else "") for d in dates])
    except (OSError, ValueError) as e:
        problems.append(f"Riot dates: {e}")

    try:
        found = events(state, now)
        beginner = {e["id"]: e for e in found if e["kind"] == "LEARN_TO_PLAY"}
        if "seen_learn" in state:
            for key, e in beginner.items():
                if key not in state["seen_learn"]:
                    alert("New Learn to Play event", f"{e['store']}: {e['name']}", e["url"])
        state["seen_learn"] = sorted(set(beginner) | set(state.get("seen_learn", [])))[-300:]
        state["local_events"] = found
        state["events_checked"] = now.isoformat(timespec="seconds")
        kinds = {}
        for e in found:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        print(f"events: {len(found)} within {MILES} miles,", len(beginner), "learn to play")
        print("event types:", kinds)
    except (OSError, ValueError, KeyError, TypeError, LookupError) as e:
        problems.append(f"Riot events: {e}")
    state["area"] = f"{MILES} miles of Midtown Manhattan"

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
        words = watchlist()
        print("loud alerts for:", [name(u) for u in sorted(urls) if wanted(u, words)])
        # Must-haves are checked first, so their alerts arrive soonest
        for u in sorted(urls, key=lambda x: (not wanted(x, words), x)):
            level = "urgent" if wanted(u, words) else "default"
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
                alert("New on Riot store", f"{name(u)} (stock: {s})", u, level)
            elif s == "in" and old in ("out", "unknown"):
                alert("IN STOCK at Riot", name(u), u, level)
            # A failed read must not erase the last real status
            products[u] = old if s == "unknown" and old else s
            time.sleep(1)
        state["products"] = products
        if unknown > len(urls) / 2:
            problems.append(f"Riot store: stock unreadable on {unknown} of {len(urls)} pages")
    except (OSError, ValueError) as e:
        problems.append(f"Riot store: {e}")

    # Drawing dates read from Riot's posts are added to the built-in ones
    windows, picks = [], {}
    known = state.get("known_windows", [])
    for a in state.get("article_info3", {}).values():
        if a.get("unread"):
            if a["url"] not in state.setdefault("unread", []):
                alert("Check this drawing post", "I could not read its dates", a["url"])
                state["unread"].append(a["url"])
        if "window" not in a:
            continue
        start, end = a["window"]
        if a.get("picks"):
            picks[a["picks"]] = [a["picks"], f"{a['item']} drawing" if a.get("item") else a["title"], a["url"]]
        if start not in [w[1] for w in windows]:
            label = f"{a['item']} drawing" if a.get("item") else a["title"]
            windows.append([label, start, end, a["url"], a.get("item", ""), a.get("region", "")])
            if start not in known and end > now.strftime("%Y-%m-%dT%H:%M"):
                alert("New drawing date added", label, a["url"])
    windows.sort(key=lambda w: w[1])
    state["known_windows"] = sorted(set(known) | {w[1] for w in windows})
    state["picks"] = sorted(picks.values())

    sent = state.setdefault("reminded", [])
    for label, start, end, url, *_ in windows:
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
