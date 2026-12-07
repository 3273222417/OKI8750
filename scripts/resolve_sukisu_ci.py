#!/usr/bin/env python3
"""Resolve the current official Manager release across supported forge migrations."""

import argparse
import json
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen


class ReleaseError(ValueError):
    def __init__(self, message, transient=False):
        super().__init__(message)
        self.transient = transient


def fetch_json(url):
    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": "OKI8750-CI-resolver", "Accept": "application/json",
                                            "Cache-Control": "no-cache"})
            with urlopen(request, timeout=30) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ReleaseError("release JSON exceeds size limit")
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ReleaseError("release response is not a JSON object")
            return value
        except HTTPError as exc:
            detail = exc.read(512).decode("utf-8", errors="replace")
            detail = re.sub(r"\s+", " ", detail)[:180]
            transient = exc.code in (408, 429) or exc.code >= 500
            error = ReleaseError(f"HTTP {exc.code}: {detail}", transient)
        except (URLError, TimeoutError, OSError) as exc:
            error = ReleaseError(f"network error: {exc}", True)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ReleaseError(f"invalid release JSON: {exc}") from exc
        if not error.transient or attempt == 2:
            raise error
        time.sleep(2)


def release_api(page, tag):
    """Only turn public URLs of supported release providers into API endpoints."""
    parsed = urlsplit(page)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.port:
        raise ReleaseError(f"unsupported release URL: {page}")
    path = unquote(parsed.path).rstrip("/")
    if parsed.hostname in ("codeberg.org", "github.com"):
        match = re.fullmatch(r"/([\w.-]+)/([\w.-]+)/releases/tag/([\w.+-]+)", path)
        if not match or match[3] != tag or any(part in (".", "..") for part in match.groups()):
            raise ReleaseError(f"unsupported release path: {page}")
        repo = f"{match[1]}/{match[2]}"
        if parsed.hostname == "github.com":
            return f"https://api.github.com/repos/{repo}/releases/tags/{quote(tag, safe='')}"
        return f"https://codeberg.org/api/v1/repos/{repo}/releases/tags/{quote(tag, safe='')}"
    if parsed.hostname == "cnb.cool":
        match = re.fullmatch(r"/([\w./-]+)/-/(?:tree|releases/tag)/([\w.+-]+)", path)
        if not match or match[2] != tag or any(part in (".", "..") for part in match[1].split("/")):
            raise ReleaseError(f"unsupported CNB release path: {page}")
        return f"https://cnb.cool/{match[1]}/-/git/raw/{quote(tag, safe='')}/manifest.json"
    raise ReleaseError(f"unsupported release host: {parsed.hostname}")


def identity(data, tag):
    if data.get("tag_name") != tag or data.get("draft"):
        raise ReleaseError("not the published manager-ci tag")
    version = re.fullmatch(r"Manager CI \(([0-9]+)\)", data.get("name", ""))
    if not version or int(version[1]) < 30000:
        raise ReleaseError("missing or invalid Manager CI version")
    target = data.get("target_commitish", "")
    body_targets = set(re.findall(r"^\s*-?\s*Commit:\s*`([0-9a-f]{40})`\s*$", data.get("body", ""), re.M))
    if re.fullmatch(r"[0-9a-f]{40}", target):
        if body_targets and body_targets != {target}:
            raise ReleaseError("release target and body commit disagree", True)
    elif len(body_targets) == 1:
        # Codeberg currently sets target_commitish=main. Bind to the exact
        # commit recorded by the publisher, never to the moving branch name.
        target = body_targets.pop()
    else:
        raise ReleaseError("release has no unambiguous exact commit", True)
    return int(version[1]), target


def select_asset(data, page, version, tag):
    origin = urlsplit(page)
    marker = "/-/tree/" if origin.hostname == "cnb.cool" else "/releases/tag/"
    if origin.hostname == "cnb.cool" and marker not in origin.path:
        marker = "/-/releases/tag/"
    repo = origin.path.split(marker, 1)[0]
    prefix = f"{repo}/-/git/raw/{tag}/apks/" if origin.hostname == "cnb.cool" else f"{repo}/releases/download/{tag}/"
    candidates = []
    for asset in data.get("assets", []):
        name = asset.get("name", "")
        match = re.fullmatch(r"SukiSU_Nova_[A-Za-z0-9.+-]+_([0-9]+)-(arm64-v8a|universal)-release[.]apk", name)
        if not match or int(match[1]) != version or re.search(r"debug|spoofed", name, re.I):
            continue
        url = asset.get("browser_download_url", "")
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != origin.netloc or parsed.username or
                parsed.query or parsed.fragment or unquote(parsed.path) != prefix + name):
            raise ReleaseError(f"untrusted or mismatched APK destination: {name}")
        size = asset.get("size")
        if type(size) is not int or not 0 < size <= 128 * 1024 * 1024:
            raise ReleaseError(f"invalid APK size: {name}")
        sha256 = asset.get("digest", "") or ""
        if sha256 and not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", sha256):
            raise ReleaseError(f"unsupported APK digest: {name}")
        candidates.append((match[2] != "arm64-v8a", name,
                           {"name": name, "url": url, "size": size, "sha256": sha256.removeprefix("sha256:").lower()}))
    if not candidates:
        raise ReleaseError(f"Manager CI {version} has no matching production arm64/universal APK", True)
    return sorted(candidates, key=lambda candidate: candidate[:2])[0][2]


def resolve(anchor_url, fallback_page, tag="manager-ci", fetch=fetch_json):
    """Keep target and APK metadata from one release, checking the official anchor."""
    errors = []
    expected = None
    candidates = []
    try:
        anchor = fetch(anchor_url)
        expected = identity(anchor, tag)
        anchor_page = anchor.get("html_url") or anchor_url.split("/api/v1/repos/", 1)[0] + "/" + anchor_url.split("/api/v1/repos/", 1)[1].replace("/releases/tags/", "/releases/tag/")
        if anchor.get("assets"):
            try:
                asset = select_asset(anchor, anchor_page, expected[0], tag)
                return {"tag": tag, "version": expected[0], "target": expected[1], "release_url": anchor_page,
                        "metadata_url": anchor_url, "asset": asset}
            except ReleaseError as exc:
                errors.append(exc)
        # Follow explicit official release links, not arbitrary text, Git
        # remotes, scripts or executable instructions from a release body.
        for page in re.findall(r"https://[^\s<>`\"']+", anchor.get("body", "")):
            page = page.rstrip(".,;)]}")
            try:
                api = release_api(page, tag)
            except ReleaseError:
                continue
            candidates.append((page, api))
    except ReleaseError as exc:
        errors.append(exc)
        print(f"Official CI metadata: {exc}", file=sys.stderr)
    if fallback_page:
        candidates.append((fallback_page, release_api(fallback_page, tag)))
    visited = {anchor_url}
    for page, api in candidates:
        if api in visited:
            continue
        visited.add(api)
        try:
            data = fetch(api)
            current = identity(data, tag)
            if expected is not None and current != expected:
                raise ReleaseError(f"mirror CI {current[0]} / {current[1]} differs from official {expected[0]} / {expected[1]}", True)
            asset = select_asset(data, page, current[0], tag)
            return {"tag": tag, "version": current[0], "target": current[1], "release_url": page,
                    "metadata_url": api, "asset": asset}
        except ReleaseError as exc:
            errors.append(exc)
            print(f"CI source {api}: {exc}", file=sys.stderr)
    transient = any(error.transient for error in errors)
    detail = "; ".join(str(error) for error in errors) or "no supported official release destination"
    raise ReleaseError(f"No usable Manager CI release: {detail}", transient)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anchor-url", required=True)
    parser.add_argument("--fallback-release-url", required=True)
    parser.add_argument("--tag", default="manager-ci")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = resolve(args.anchor_url, args.fallback_release_url, args.tag)
        temp = args.output.with_suffix(args.output.suffix + ".tmp")
        temp.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        temp.replace(args.output)
    except (ReleaseError, OSError) as exc:
        print(f"SukiSU-Nova CI discovery failed: {exc}", file=sys.stderr)
        # The shell retries only a transient outage or a rolling publish race.
        return 2 if getattr(exc, "transient", False) else 3
    print(f"Resolved Manager CI {result['version']}: {result['target']} from {result['release_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
