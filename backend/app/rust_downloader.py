"""Use Rust's pooled HTTP range transfers for creator-enabled originals."""
from __future__ import annotations

from yt_dlp.downloader.external import ExternalFD, _BY_NAME
from yt_dlp.downloader.http import HttpFD

from .native_engine import core


class CrateFD(ExternalFD):
    SUPPORTED_PROTOCOLS = ("http", "https")

    @classmethod
    def available(cls, path=None):
        return True

    def _call_downloader(self, tmpfilename, info_dict):
        url = info_dict["url"]
        headers = dict(info_dict.get("http_headers") or {})
        cookie = self.ydl.cookiejar.get_cookie_header(url)
        if cookie:
            headers["Cookie"] = cookie
        workers = min(32, max(1, self.params.get("concurrent_fragment_downloads", 8)))
        retries = min(10, self.params.get("retries", 3))
        try:
            core().download_many([(url, tmpfilename, None)], headers, workers, retries, True)
            return 0
        except (ImportError, OSError):
            # Retry only the same authorized file. Native errors can include
            # temporary signed URLs, so keep them out of the activity log.
            self.report_warning("Retrying original file with yt-dlp.")
            return 0 if HttpFD(self.ydl, self.params).real_download(tmpfilename, info_dict) else 1


def register():
    _BY_NAME["crate"] = CrateFD
