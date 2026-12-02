"""Photo candidate collection must never misattribute relatives' photos."""
import enricher_harness as harness

HANDLES = harness.install_stubs()
collect_photo_candidates = HANDLES["report_builder"].collect_photo_candidates


def _node(nid, ntype, label, props=None):
    return {"id": nid, "type": ntype, "label": label, "props": props or {}}


def _edge(frm, to, label="HAS_IMAGE"):
    return {"id": f"{frm}-{to}", "source": frm, "target": to, "label": label,
            "props": {}}


def test_family_member_photos_are_not_subject_candidates():
    subject = _node("1", "individual", "James A Labaume", {
        "photo_url": "https://images.findagrave.com/photos/2026/134/"
                     "300260244_abc.jpeg",
        "source": "thatsthem",
    })
    father = _node("2", "individual", "Roy MacNeil LaBaume", {
        "photo_url": "https://images.findagrave.com/photos/2021/122/"
                     "46128878_xyz.jpeg?size=photoThumbnails",
        "source": "findagrave",
    })
    account = _node("3", "socialaccount", "james@X", {
        "avatar_url": "https://pbs.twimg.com/profile_images/james.jpg",
        "source": "idcrawl",
    })
    nodes = [subject, father, account]
    edges = [
        _edge("1", "2", "RELATED_TO"),
        _edge("1", "3", "HAS_ACCOUNT"),
    ]
    candidates = collect_photo_candidates("1", nodes, edges)
    urls = [c["url"] for c in candidates]
    assert any("300260244" in u for u in urls)
    assert not any("46128878" in u for u in urls)
    assert any("pbs.twimg.com" in u for u in urls)
    # FindAGrave provenance wins over the stale node source stamp.
    memorial = [c for c in candidates if "300260244" in c["url"]][0]
    assert memorial["source"] == "findagrave"


def test_polluted_anchor_photo_urls_are_filtered_by_owner():
    father_url = ("https://images.findagrave.com/photos/2021/122/"
                  "46128878_xyz.jpeg?size=photoThumbnails")
    subject = _node("1", "individual", "James A Labaume", {
        "photo_url": "https://images.findagrave.com/photos/2026/134/"
                     "300260244_abc.jpeg",
        # An earlier run stored the father's thumbnail on the subject.
        "photo_urls": ["https://images.findagrave.com/photos/2026/134/"
                       "300260244_abc.jpeg", father_url],
        "source": "photo-collector",
    })
    father = _node("2", "individual", "Roy MacNeil LaBaume", {
        "photo_url": father_url,
        "source": "findagrave",
    })
    candidates = collect_photo_candidates(
        "1", [subject, father], [_edge("1", "2", "RELATED_TO")])
    urls = [c["url"] for c in candidates]
    assert father_url not in urls
    assert any("300260244" in u for u in urls)
