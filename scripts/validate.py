#!/usr/bin/env python3
"""공지 파일 형식 검사. 표준 라이브러리만 쓴다.

공지 파일은 플랫폼별로 따로 있다: iOS 앱은 `notices.json`, Android 앱은 `notices-android.json` 만 읽는다.
일반 공지 형식은 같고, 강제 업데이트(`"type": "forceUpdate"`)의 키만 플랫폼마다 다르다
(iOS `forceUpdateBuildNumber`·`appStoreURL`, Android `forceUpdateVersionCode`).
앱(냥자리 NoticeFeed, 두 플랫폼 같은 이름)은 잘못된 공지를 조용히 빼고 넘어가므로, 여기서는 앱보다 엄격하게
모르는 키(오타)까지 오류로 잡는다.
사용법: python3 scripts/validate.py [파일 …]  (파일을 주지 않으면 두 파일 모두. 이름이 `-android.json` 으로 끝나면 Android 규칙)
"""

from __future__ import annotations

import json
import re
import struct
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
# 이 레포가 GitHub Pages 로 나가는 주소. 그림 주소가 이 아래면 레포 안 파일을 찾아 크기를 본다.
SITE = "https://zopandagom.github.io/catnap-notice/"

FEED_BYTE_LIMIT = 64 * 1024  # iOS NoticeClientImpl.feedByteLimit, Android FeedNoticeRepository.FEED_BYTE_LIMIT
IMAGE_BYTE_LIMIT = 2 * 1024 * 1024  # iOS NoticeClientImpl.imageByteLimit, Android FeedNoticeRepository.IMAGE_BYTE_LIMIT
IMAGE_MAX_PIXELS = 2048  # iOS NoticeImage.maxPixelLength, Android NoticeImage.MAX_PIXEL_LENGTH (긴 변)

LANGUAGES = ["ko", "en", "ja", "zh-Hans", "zh-Hant", "fr", "es", "de", "pt-BR", "it"]  # 앱 AppLanguage (두 플랫폼 같음)
NOTICE_KEYS = {"id", "type", "startsAt", "endsAt", "minAppVersion", "maxAppVersion", "actionLink", "localizations"}
# 강제 업데이트 항목(`"type": "forceUpdate"`). 앱은 기간·버전 범위를 보지 않고 버전이 낮으면 무조건 띄우므로
# startsAt·endsAt·min/maxAppVersion 은 쓰지 않는다(써도 앱이 무시해 헷갈린다).
FORCE_KEYS = {"id", "type", "forceUpdateBuildNumber", "appStoreURL", "localizations"}
FORCE_BLOCK_KEYS = {"text", "actionTitle"}
# Android 파일의 강제 업데이트 항목(`"type": "forceUpdate"`). Play 스토어 주소는 앱이 자기 패키지 이름으로 만들므로 받지 않는다.
# 기간·버전 범위를 쓰지 않는 것은 iOS 와 같다. 언어 블록은 FORCE_BLOCK_KEYS 를 같이 쓴다.
ANDROID_FORCE_KEYS = {"id", "type", "forceUpdateVersionCode", "localizations"}
# Play Console 이 받는 versionCode 의 상한.
PLAY_MAX_VERSION_CODE = 2_100_000_000
TYPES = ("notice", "forceUpdate")
# 플랫폼별 공지 파일. 파일 이름이 이 접미사로 끝나면 Android 규칙으로 검사한다.
FEEDS = ("notices.json", "notices-android.json")
ANDROID_SUFFIX = "-android.json"
BLOCK_KEYS = {"text", "image", "imageDescription", "confirmTitle", "actionTitle"}
# 앱의 ISO8601DateFormatter 기본 형식: 초까지, 시간대(Z 또는 +09:00) 필수, 소수 초 없음.
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")
VERSION_PATTERN = re.compile(r"^\d+(\.\d+)*$")
# 추가 버튼 링크: 이 접두어 뒤의 퍼센트 인코딩된 https 주소는 앱 안 브라우저, 그 밖은 앱 밖에서 연다.
APP_SCHEME = "catnap-pandagom"
INTERNAL_PREFIX = f"{APP_SCHEME}://internal-url="
REQUIRED_LANGUAGES = ["ko", "en"]  # ko: 앱이 마지막에 고르는 언어, en: 지원하지 않는 언어 기기가 보는 언어
# 냥자리의 App Store 앱 ID(숫자). 설정하면 appStoreURL 의 id 가 이것과 같아야 한다. 비어 있으면(출시 전) 보지 않는다.
APP_STORE_ID = ""
# App Store 에 나온 가장 높은 냥자리 빌드 번호(CFBundleVersion, 정수). 새 빌드가 App Store 에 나오면 올린다.
# 설정하면 forceUpdateBuildNumber 가 이보다 클 수 없다(아직 나오지 않은 빌드로 모든 사용자를 가두지 않게).
# App Store 조회(iTunes lookup)는 빌드 번호를 알려 주지 않아 손으로 적는다. None 이면(출시 전) 보지 않는다.
RELEASED_BUILD_NUMBER: int | None = None
# 전체(100%) 출시가 끝난 가장 높은 Android versionCode(앱 레포 `app/build.gradle.kts` 의 `versionCode`, 정수).
# 설정하면 forceUpdateVersionCode 가 이보다 클 수 없다(아직 받을 수 없는 버전으로 사용자를 가두지 않게).
# Play 단계적 출시 중에는 올리지 않는다: 출시 비율 밖 사용자는 Play 에서 새 버전을 받을 수 없어 강제 업데이트에 갇힌다
# (iOS 단계적 배포는 수동 업데이트가 열려 있어 다르다). 100% 가 된 뒤에 올린다.
# minSdk 를 올렸거나 기기 카탈로그에서 뺀 버전으로는 강제 업데이트하지 않는다(그 기기는 새 버전을 받을 수 없어 갇힌다).
# None 이면(출시 전) 보지 않고 경고만 한다.
RELEASED_VERSION_CODE: int | None = None
APP_STORE_PATH = re.compile(r"^/(?:[a-z]{2}/)?app/(?:[A-Za-z0-9%._~-]+/)?id([0-9]+)$")

# 파일 하나를 검사하는 동안의 상태. validate_file 이 파일마다 비운다.
errors: list[str] = []
warnings: list[str] = []
# 지금 검사하는 파일이 Android 파일인지.
android = False
# iOS 강제 업데이트 항목: (where, forceUpdateBuildNumber, App Store URL 의 앱 ID)
force_updates: list[tuple[str, int | None, str | None]] = []
# Android 강제 업데이트 항목: (where, forceUpdateVersionCode)
android_force_updates: list[tuple[str, int | None]] = []


def error(where: str, message: str) -> None:
    errors.append(f"{where}: {message}")


def non_empty(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


def is_https(value: str) -> bool:
    url = urlparse(value)
    return url.scheme.lower() == "https" and bool(url.hostname)


def parse_date(where: str, value):
    if not isinstance(value, str) or not DATE_PATTERN.match(value):
        error(where, f"날짜는 2026-12-01T00:00:00+09:00 형식이어야 합니다: {value!r}")
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        error(where, f"없는 날짜입니다: {value!r}")
        return None


def parse_version(where: str, value):
    if not isinstance(value, str) or not VERSION_PATTERN.match(value):
        error(where, f"버전은 1.2.3 처럼 점으로 나눈 숫자여야 합니다: {value!r}")
        return None
    return [int(part) for part in value.split(".")]


def version_less(a: list[int], b: list[int]) -> bool:
    count = max(len(a), len(b))
    return a + [0] * (count - len(a)) < b + [0] * (count - len(b))


def image_size(data: bytes):
    """PNG·JPEG 의 (가로, 세로). 모르는 형식이면 None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
                index += 1 if marker == 0xFF else 2
                continue
            length = struct.unpack(">H", data[index + 2 : index + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[index + 5 : index + 9])
                return width, height
            index += 2 + length
    return None


def check_image(where: str, value: str) -> None:
    if not is_https(value):
        error(where, f"그림 주소는 https 여야 합니다: {value!r}")
        return
    if not value.startswith(SITE):
        return  # 다른 호스트의 그림은 주소 형식만 본다.
    path = ROOT / value[len(SITE) :]
    if not path.is_file():
        error(where, f"레포에 그림 파일이 없습니다: {path.relative_to(ROOT)}")
        return
    data = path.read_bytes()
    if len(data) > IMAGE_BYTE_LIMIT:
        error(where, f"그림이 2MB 를 넘습니다 ({len(data)} 바이트): {path.relative_to(ROOT)}")
    size = image_size(data)
    if size is None:
        error(where, f"PNG·JPEG 가 아니거나 읽을 수 없습니다: {path.relative_to(ROOT)}")
    elif min(size) <= 0 or max(size) > IMAGE_MAX_PIXELS:
        error(where, f"그림 긴 변이 {IMAGE_MAX_PIXELS}px 를 넘습니다 ({size[0]}x{size[1]}): {path.relative_to(ROOT)}")


def check_link(where: str, value) -> None:
    """앱 규칙(냥자리 iOS Core `LinkDestination`, Android `:core:model` `LinkDestination`): `catnap-pandagom://internal-url=<완전히 인코딩한 https 주소>` 는 앱 안 브라우저,
    https·itms-apps(host 있음)·mailto(주소 있음)는 앱 밖에서 연다. 그 밖은 앱이 팝업만 닫으므로 여기서 막는다.
    Android 에는 itms-apps 를 여는 앱이 없어(팝업만 닫힌다) Android 파일에서는 막는다."""
    if not non_empty(value):
        error(where, "비어 있지 않은 문자열이어야 합니다")
        return
    if value != value.strip() or re.search(r"\s", value):
        error(where, f"공백이 섞이면 앱이 열지 않습니다: {value!r}")
        return
    if value.startswith(INTERNAL_PREFIX):
        encoded = value[len(INTERNAL_PREFIX) :]
        # quote(주소, safe="") 결과만 받는다. 인코딩하지 않은 문자가 섞인 형태는 앱이 지원하지 않는다.
        if not re.fullmatch(r"[A-Za-z0-9._~%-]+", encoded) or not is_https(unquote(encoded)):
            error(where, f"internal-url= 뒤에는 퍼센트 인코딩한 https 주소가 와야 합니다: {value!r}")
        return
    url = urlparse(value)
    scheme = url.scheme.lower()
    if scheme == APP_SCHEME:
        error(where, f"{APP_SCHEME}:// 링크는 internal-url= 형태만 씁니다. 그 밖은 앱이 무시합니다: {value!r}")
    elif scheme == "itms-apps" and android:
        error(where, f"Android 에는 itms-apps 를 여는 앱이 없습니다. https 링크를 씁니다: {value!r}")
    elif scheme in ("https", "itms-apps"):
        if not url.hostname:
            error(where, f"주소에 host 가 없습니다: {value!r}")
    elif scheme == "mailto":
        if not url.path:
            error(where, f"mailto: 뒤에 메일 주소가 없습니다: {value!r}")
    else:
        error(where, f"앱이 여는 링크는 catnap-pandagom://internal-url=…·https·itms-apps·mailto 뿐입니다: {value!r}")


def check_block(where: str, block, has_link: bool) -> None:
    if not isinstance(block, dict):
        error(where, "언어 블록은 객체여야 합니다")
        return
    for key in block.keys() - BLOCK_KEYS:
        error(where, f"모르는 키 {key!r} (쓸 수 있는 키: {', '.join(sorted(BLOCK_KEYS))})")
    for key in BLOCK_KEYS & block.keys():
        if not isinstance(block[key], str):
            error(where, f"{key} 는 문자열이어야 합니다")
    if not non_empty(block.get("text")) and not non_empty(block.get("image")):
        error(where, "text 와 image 중 하나는 있어야 합니다")
    if non_empty(block.get("image")):
        check_image(f"{where}.image", block["image"])
        if not non_empty(block.get("imageDescription")):
            error(where, "image 가 있으면 VoiceOver 용 imageDescription 도 넣어 주세요")
    has_title = non_empty(block.get("actionTitle"))
    if has_title and not has_link:
        error(where, "actionTitle 이 있는데 공지에 actionLink 가 없습니다")
    if has_link and not has_title:
        error(where, "공지에 actionLink 가 있는데 이 언어에 actionTitle 이 없어 버튼이 안 보입니다")


def check_app_store_url(where: str, value) -> str | None:
    """강제 업데이트 버튼 링크. 앱 검사(scheme·host·user/port·마지막 조각 id+숫자)보다 엄격하다. 앱 ID 를 돌려준다."""
    if not non_empty(value):
        error(where, "appStoreURL 은 비어 있지 않은 문자열이어야 합니다")
        return None
    url = urlparse(value)
    match = APP_STORE_PATH.match(url.path)
    if (
        url.scheme not in ("itms-apps", "https")
        or url.netloc != "apps.apple.com"
        or url.params or url.query or url.fragment
        or not match
    ):
        error(where, "itms-apps://apps.apple.com/app/id<숫자> 형식이어야 합니다 "
              f"(또는 https, /kr/app/<이름>/id<숫자>. 쿼리·포트 없음): {value!r}")
        return None
    return match.group(1)


def check_force_block(where: str, block) -> None:
    if not isinstance(block, dict):
        error(where, "언어 블록은 객체여야 합니다")
        return
    for key in block.keys() - FORCE_BLOCK_KEYS:
        error(where, f"강제 업데이트에 쓰지 않는 키 {key!r} (쓸 수 있는 키: {', '.join(sorted(FORCE_BLOCK_KEYS))})")
    if not non_empty(block.get("text")):
        error(where, "강제 업데이트 안내 text 는 꼭 있어야 합니다")
    if "actionTitle" in block and not non_empty(block["actionTitle"]):
        error(where, "actionTitle 은 비어 있지 않은 문자열이어야 합니다 (없으면 앱 기본 \"업데이트\")")


def check_notice(index: int, notice, seen_ids: set[str]) -> None:
    where = f"notices[{index}]"
    if not isinstance(notice, dict):
        error(where, "공지는 객체여야 합니다")
        return
    kind = notice.get("type", "notice")
    if kind not in TYPES:
        error(where, f"type 은 {' 또는 '.join(TYPES)} 이어야 합니다 (없으면 notice): {kind!r}")
        return
    if kind == "forceUpdate":
        allowed = ANDROID_FORCE_KEYS if android else FORCE_KEYS
    else:
        allowed = NOTICE_KEYS
    for key in notice.keys() - allowed:
        error(where, f"{kind} 에 쓰지 않는 키 {key!r} (쓸 수 있는 키: {', '.join(sorted(allowed))})")

    notice_id = notice.get("id")
    if not non_empty(notice_id):
        error(where, "id 는 비어 있지 않은 문자열이어야 합니다")
    else:
        where = f"notices[{index}] ({notice_id})"
        if notice_id.strip() in seen_ids:
            error(where, "id 가 겹칩니다. 앱은 앞의 공지만 봅니다")
        seen_ids.add(notice_id.strip())

    starts = parse_date(f"{where}.startsAt", notice["startsAt"]) if "startsAt" in notice else None
    ends = parse_date(f"{where}.endsAt", notice["endsAt"]) if "endsAt" in notice else None
    if starts and ends and starts >= ends:
        error(where, "startsAt 은 endsAt 보다 앞이어야 합니다")

    if kind == "forceUpdate":
        if android:
            check_android_force_update(where, notice)
        else:
            check_force_update(where, notice)
        return

    low = parse_version(f"{where}.minAppVersion", notice["minAppVersion"]) if "minAppVersion" in notice else None
    high = parse_version(f"{where}.maxAppVersion", notice["maxAppVersion"]) if "maxAppVersion" in notice else None
    if low and high and version_less(high, low):
        error(where, "minAppVersion 이 maxAppVersion 보다 큽니다")

    has_link = "actionLink" in notice
    if has_link:
        check_link(f"{where}.actionLink", notice["actionLink"])

    blocks = notice.get("localizations")
    if not isinstance(blocks, dict) or not blocks:
        error(where, "localizations 는 언어별 블록이 든 객체여야 합니다")
        return
    for key in blocks.keys() - set(LANGUAGES):
        error(where, f"모르는 언어 {key!r} (쓸 수 있는 언어: {', '.join(LANGUAGES)})")
    for language in REQUIRED_LANGUAGES:
        if language not in blocks:
            error(where, f"{language} 블록은 꼭 있어야 합니다 (ko·en 필수)")
    for language in LANGUAGES:
        if language in blocks:
            check_block(f"{where}.localizations.{language}", blocks[language], has_link)


def check_force_update(where: str, notice) -> None:
    build = None
    value = notice.get("forceUpdateBuildNumber")
    if "forceUpdateBuildNumber" not in notice:
        error(where, "forceUpdateBuildNumber 는 꼭 있어야 합니다")
    elif isinstance(value, bool) or not isinstance(value, int) or value < 1:
        # 앱은 JSON 정수만 받는다("12" 같은 문자열·12.5·0 이하는 그 항목을 뺀다).
        error(f"{where}.forceUpdateBuildNumber", f"1 이상 정수(따옴표 없이)여야 합니다: {value!r}")
    else:
        build = value
    app_id = check_app_store_url(f"{where}.appStoreURL", notice.get("appStoreURL"))
    force_updates.append((where, build, app_id))
    check_force_localizations(where, notice)


def check_android_force_update(where: str, notice) -> None:
    code = None
    value = notice.get("forceUpdateVersionCode")
    if "forceUpdateVersionCode" not in notice:
        error(where, "forceUpdateVersionCode 는 꼭 있어야 합니다")
    elif isinstance(value, bool) or not isinstance(value, int) or value < 1:
        # Android 앱은 따옴표 없는 JSON 정수만 받는다("2" 같은 문자열·2.5·0 이하는 그 항목을 뺀다. 2.0 은 2 로 읽지만 여기서는 막는다).
        error(f"{where}.forceUpdateVersionCode", f"1 이상 정수(따옴표 없이)여야 합니다: {value!r}")
    elif value > PLAY_MAX_VERSION_CODE:
        error(f"{where}.forceUpdateVersionCode", f"Play versionCode 상한({PLAY_MAX_VERSION_CODE})을 넘습니다: {value!r}")
    else:
        code = value
    android_force_updates.append((where, code))
    check_force_localizations(where, notice)


def check_force_localizations(where: str, notice) -> None:
    """강제 업데이트(두 플랫폼)의 언어 블록. 앱은 없어도 기본 문구로 띄우지만 여기서는 ko·en 과 안내 글을 요구한다."""
    blocks = notice.get("localizations")
    if not isinstance(blocks, dict) or not blocks:
        error(where, "localizations 는 언어별 블록이 든 객체여야 합니다")
        return
    for key in blocks.keys() - set(LANGUAGES):
        error(where, f"모르는 언어 {key!r} (쓸 수 있는 언어: {', '.join(LANGUAGES)})")
    for language in REQUIRED_LANGUAGES:
        if language not in blocks:
            error(where, f"{language} 블록은 꼭 있어야 합니다 (ko·en 필수)")
    for language in LANGUAGES:
        if language in blocks:
            check_force_block(f"{where}.localizations.{language}", blocks[language])


def check_force_updates_against_store() -> None:
    """강제 업데이트는 많아야 1개. 설정돼 있으면 앱 ID 가 냥자리이고 빌드 번호가 출시된 빌드 이하여야 한다."""
    if len(force_updates) > 1:
        error("notices", f"강제 업데이트 항목은 하나만 둡니다 ({len(force_updates)}개)")
    if not force_updates:
        return
    if not APP_STORE_ID:
        warnings.append("앱 ID 미설정(APP_STORE_ID): appStoreURL 의 앱 ID 검사를 건너뜀 (출시 전 테스트용)")
    if RELEASED_BUILD_NUMBER is None:
        warnings.append("출시 빌드 미설정(RELEASED_BUILD_NUMBER): 빌드 번호 상한 검사를 건너뜀 (출시 전 테스트용)")
    for where, build, app_id in force_updates:
        if APP_STORE_ID and app_id is not None and app_id != APP_STORE_ID:
            error(f"{where}.appStoreURL", f"앱 ID 가 냥자리({APP_STORE_ID})가 아닙니다: id{app_id}")
        if RELEASED_BUILD_NUMBER is not None and build is not None and build > RELEASED_BUILD_NUMBER:
            error(f"{where}.forceUpdateBuildNumber",
                  f"App Store 에 나온 빌드({RELEASED_BUILD_NUMBER})보다 큽니다: {build}. 모든 사용자가 갇힙니다")


def check_android_force_updates() -> None:
    """Android 파일의 강제 업데이트는 많아야 1개. 설정돼 있으면 versionCode 가 전체 출시된 버전 이하여야 한다."""
    if len(android_force_updates) > 1:
        error("notices", f"Android 강제 업데이트 항목은 하나만 둡니다 ({len(android_force_updates)}개)")
    if not android_force_updates:
        return
    if RELEASED_VERSION_CODE is None:
        warnings.append("출시 versionCode 미설정(RELEASED_VERSION_CODE): versionCode 상한 검사를 건너뜀 (출시 전 테스트용)")
        return
    for where, code in android_force_updates:
        if code is not None and code > RELEASED_VERSION_CODE:
            error(f"{where}.forceUpdateVersionCode",
                  f"전체 출시된 versionCode({RELEASED_VERSION_CODE})보다 큽니다: {code}. 모든 Android 사용자가 갇힙니다")


def validate_file(path: Path) -> int:
    """파일 하나를 검사해 결과를 출력한다. 문제가 있으면 1."""
    global android
    errors.clear()
    warnings.clear()
    force_updates.clear()
    android_force_updates.clear()
    android = path.name.endswith(ANDROID_SUFFIX)
    platform = "Android" if android else "iOS"
    raw = path.read_bytes()
    if len(raw) > FEED_BYTE_LIMIT:
        error(path.name, f"파일이 64KB 를 넘습니다 ({len(raw)} 바이트). 앱이 받지 않습니다")
    try:
        feed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exception:
        error(path.name, f"JSON 이 아닙니다: {exception}")
        feed = None

    if feed is not None:
        if not isinstance(feed, dict) or not isinstance(feed.get("notices"), list):
            error(path.name, '최상위는 {"notices": [...]} 여야 합니다')
        else:
            for key in feed.keys() - {"notices"}:
                error(path.name, f"모르는 최상위 키 {key!r}")
            seen_ids: set[str] = set()
            for index, notice in enumerate(feed["notices"]):
                check_notice(index, notice, seen_ids)
            if android:
                check_android_force_updates()
            else:
                check_force_updates_against_store()

    for line in warnings:
        print(f"WARN: {path.name}: {line}")

    if errors:
        print(f"FAIL: {path.name} ({platform}) 에 문제 {len(errors)}개", file=sys.stderr)
        for line in errors:
            print(f"  - {line}", file=sys.stderr)
        return 1
    count = len(feed["notices"])
    print(f"PASS: {path.name} ({platform}, 공지 {count}개)")
    return 0


def main() -> int:
    paths = [Path(arg) for arg in sys.argv[1:]] or [ROOT / name for name in FEEDS]
    failed = 0
    for path in paths:
        failed |= validate_file(path)
    return failed


if __name__ == "__main__":
    sys.exit(main())
