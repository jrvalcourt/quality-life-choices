#!/usr/bin/env python3
"""
One-off migration script: pulls content from the live qualitylifechoices.com
WordPress REST API and generates Jekyll source files (_posts/, about.md,
_data/authors.yml) plus a local copy of every referenced image.

Usage:
    python3 scripts/migrate.py

Safe to re-run: it overwrites its own generated output each time.
"""
import html
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import requests

SITE = "https://qualitylifechoices.com"
BASEURL = "/quality-life-choices"  # matches _config.yml's `baseurl`
# The host's WAF returns 406 for the default python-requests/Mozilla-style
# User-Agent on some wp-json endpoints (e.g. /users); a curl-style UA passes.
HEADERS = {"User-Agent": "curl/8.4.0"}
ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = ROOT / "_posts"
IMAGES_DIR = ROOT / "assets" / "images"
DATA_DIR = ROOT / "_data"

# WordPress upload URLs to rewrite to local assets. i0.wp.com is Jetpack's
# image CDN mirror of the same wp-content/uploads files.
UPLOAD_HOST_PATTERNS = [
    re.compile(r"https?://qualitylifechoices\.com/wp-content/uploads/[^\s\"')]+"),
    re.compile(r"https?://i0\.wp\.com/qualitylifechoices\.com/wp-content/uploads/[^\s\"')]+"),
]
# Internal links to other site pages/posts (not uploads) get rewritten to
# root-relative paths under BASEURL instead of pointing at the live site.
INTERNAL_LINK_PATTERN = re.compile(r"https?://qualitylifechoices\.com(/[^\s\"')]*)")


def api_get(path, params=None):
    params = dict(params or {})
    params.setdefault("per_page", 100)
    resp = requests.get(
        f"{SITE}/wp-json/wp/v2/{path}", params=params, headers=HEADERS, timeout=30
    )
    resp.raise_for_status()
    return resp.json()


def download_image(url: str) -> str:
    """Download url into assets/images/ (if not already present) and return
    the local basename."""
    clean_url = url.split("?")[0]
    basename = Path(urlsplit(clean_url).path).name
    dest = IMAGES_DIR / basename
    if not dest.exists():
        resp = requests.get(url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
        print(f"  downloaded {basename} ({len(resp.content)} bytes)")
    return basename


def collect_and_download_images(html_text: str) -> None:
    for pattern in UPLOAD_HOST_PATTERNS:
        for match in pattern.findall(html_text):
            download_image(match)


def rewrite_urls(html_text: str) -> str:
    def upload_sub(match):
        basename = Path(urlsplit(match.group(0).split("?")[0]).path).name
        return f"{BASEURL}/assets/images/{basename}"

    for pattern in UPLOAD_HOST_PATTERNS:
        html_text = pattern.sub(upload_sub, html_text)

    def internal_sub(match):
        path = match.group(1)
        if path.startswith("/wp-content/") or path.startswith("/wp-json/"):
            return match.group(0)  # already handled above, or not migrated
        return f"{BASEURL}{path}"

    html_text = INTERNAL_LINK_PATTERN.sub(internal_sub, html_text)
    html_text = html_text.replace("http://qualitylifechoices.com", f"{BASEURL}/")
    return html_text


def front_matter(fields: dict) -> str:
    """Render a YAML front-matter block. Values are JSON-encoded, which is
    valid YAML flow syntax and sidesteps hand-rolled YAML escaping."""
    lines = ["---"]
    for key, value in fields.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    lines.append("---")
    return "\n".join(lines) + "\n"


def main():
    POSTS_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    print("Fetching users...")
    users = api_get("users")
    authors = {}
    for user in users:
        authors[user["slug"]] = {
            "name": user["name"],
            "gravatar": user["avatar_urls"]["96"],
            "link": f"/author/{user['slug']}/",
        }
    (DATA_DIR / "authors.yml").write_text(
        "\n".join(
            f"{slug}:\n  name: {json.dumps(info['name'], ensure_ascii=False)}\n"
            f"  gravatar: {json.dumps(info['gravatar'], ensure_ascii=False)}\n"
            f"  link: {json.dumps(info['link'], ensure_ascii=False)}"
            for slug, info in authors.items()
        )
        + "\n",
        encoding="utf-8",
    )
    author_by_id = {user["id"]: user["slug"] for user in users}
    print(f"  {len(authors)} authors -> _data/authors.yml")

    print("Fetching comments...")
    all_comments = api_get("comments", {"orderby": "id", "order": "asc"})
    comments_by_post = {}
    for c in all_comments:
        comments_by_post.setdefault(c["post"], []).append(
            {
                "id": c["id"],
                "parent": c["parent"],
                "author_name": c["author_name"] or "Anonymous",
                "date": c["date"],
                "content": rewrite_urls(c["content"]["rendered"]),
            }
        )
    print(f"  {len(all_comments)} comments across {len(comments_by_post)} posts")

    print("Fetching posts...")
    posts = api_get("posts", {"orderby": "date", "order": "asc"})
    for post in posts:
        title = html.unescape(re.sub("<[^>]+>", "", post["title"]["rendered"]))
        # Use the site's local `date` (not `date_gmt`) since that's what the
        # original WordPress permalinks (/YYYY/MM/DD/slug/) were built from.
        date_local = post["date"]
        slug = post["slug"]
        file_date = date_local.split("T")[0]
        content = rewrite_urls(post["content"]["rendered"])
        collect_and_download_images(post["content"]["rendered"])

        fields = {
            "layout": "post",
            "title": title,
            "date": date_local,
            "author": author_by_id.get(post["author"], "admin"),
            "categories": ["qlc"],
            "permalink": f"/{file_date[:4]}/{file_date[5:7]}/{file_date[8:10]}/{slug}/",
        }
        comments = comments_by_post.get(post["id"], [])
        if comments:
            fields["comments"] = comments

        out_path = POSTS_DIR / f"{file_date}-{slug}.html"
        out_path.write_text(front_matter(fields) + content, encoding="utf-8")
    print(f"  wrote {len(posts)} files to _posts/")

    print("Fetching About page...")
    pages = api_get("pages")
    about = next(p for p in pages if p["slug"] == "about")
    about_content = rewrite_urls(about["content"]["rendered"])
    collect_and_download_images(about["content"]["rendered"])
    about_fields = {
        "layout": "page",
        "title": "About",
        "permalink": "/about/",
    }
    (ROOT / "about.html").write_text(
        front_matter(about_fields) + about_content, encoding="utf-8"
    )
    print("  wrote about.html")

    # Favicon/logo and the two Elementor hero banner images are referenced
    # from the layouts/CSS rather than from any post or page content, so
    # they wouldn't otherwise be picked up by collect_and_download_images.
    # (Deliberately not bulk-downloading the whole media library here: most
    # of it is unused screenshots/personal photos never rendered anywhere
    # on the site.)
    print("Fetching favicon/logo + hero images...")
    for name in [
        "cropped-cropped-cropped-cropped-Screen-Shot-2017-12-09-at-1.41.00-PM.png",
        "cropped-pexels-photo-4202998.jpeg",
        "cropped-pexels-photo-17207755.jpeg",
    ]:
        download_image(f"{SITE}/wp-content/uploads/2017/12/{name}")

    print("Done.")


if __name__ == "__main__":
    main()
