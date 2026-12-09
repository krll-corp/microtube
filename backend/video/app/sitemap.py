import re
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi.responses import Response

# Keep each sitemap below 50 MB even when its text needs XML escaping.
SITEMAP_PAGE_SIZE = 2000
SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"
VIDEO_NAMESPACE = "http://www.google.com/schemas/sitemap-video/1.1"
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def xml_response(root):
    return Response(tostring(root, encoding="utf-8", xml_declaration=True), media_type="application/xml",
                    headers={"Cache-Control": "public, max-age=300"})


def sitemap_index(origin, pages):
    root = Element("sitemapindex", xmlns=SITEMAP_NAMESPACE)
    for page in range(1, pages + 1):
        SubElement(SubElement(root, "sitemap"), "loc").text = f"{origin}sitemap.xml?page={page}"
    return xml_response(root)


def video_sitemap(origin, rows, *, include_home):
    root = Element("urlset", {"xmlns": SITEMAP_NAMESPACE, "xmlns:video": VIDEO_NAMESPACE})
    if include_home:
        SubElement(SubElement(root, "url"), "loc").text = origin
    for video_id, title, description, duration in rows:
        entry = SubElement(root, "url")
        SubElement(entry, "loc").text = f"{origin}?video={video_id}"
        title = INVALID_XML.sub("", title or "").strip()
        description = INVALID_XML.sub("", description or "").strip()
        if not title or not description:
            continue
        video = SubElement(entry, "video:video")
        SubElement(video, "video:thumbnail_loc").text = f"{origin}api/video/thumbnail?id={video_id}"
        SubElement(video, "video:title").text = title
        SubElement(video, "video:description").text = description
        SubElement(video, "video:content_loc").text = f"{origin}api/video/videos?id={video_id}"
        if type(duration) in (int, float) and 1 <= duration <= 28800:
            SubElement(video, "video:duration").text = str(int(duration))
    return xml_response(root)
