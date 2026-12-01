"""Keyless popularity parsing: YouTube renames its renderers, not the data.

The two shapes below are what the channel "Popular" tab and the trending feed
embed today (``videoRenderer`` in older markup, ``lockupViewModel`` in newer).
"""

import json

import pytest

from src.popular_discovery import (
    PopularDiscoveryError,
    PopularVideo,
    discover,
    parse_count,
    parse_duration_label,
    parse_popular_videos,
    rank_by_popularity,
    region_for_language,
)


def _page(items, *, kind: str) -> str:
    if kind == "legacy":
        content = {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": items}}]}}
    else:
        content = {"richGridRenderer": {"contents": items}}
    payload = {
        "contents": {
            "twoColumnBrowseResultsRenderer": {
                "tabs": [{"tabRenderer": {"content": content}}]
            }
        }
    }
    return "<script>var ytInitialData = " + json.dumps(payload) + ";</script>"


LEGACY_ITEMS = [
    {
        "videoRenderer": {
            "videoId": "aaaaaaaaaaa",
            "title": {"runs": [{"text": "Podcast Folge 12"}]},
            "ownerText": {"runs": [{"text": "Kanal Eins"}]},
            "viewCountText": {"simpleText": "1.234.567 Aufrufe"},
            "lengthText": {"simpleText": "12:34"},
            "publishedTimeText": {"simpleText": "vor 2 Tagen"},
        }
    },
    {
        "videoRenderer": {
            "videoId": "bbbbbbbbbbb",
            "title": {"simpleText": "Kurzer Clip"},
            "viewCountText": {"simpleText": "847 Aufrufe"},
            "lengthText": {"simpleText": "0:45"},
        }
    },
]

MODERN_ITEMS = [
    {
        "richItemRenderer": {
            "content": {
                "lockupViewModel": {
                    "contentId": "ccccccccccc",
                    "metadata": {
                        "lockupMetadataViewModel": {
                            "title": {"content": "Langes Interview"},
                            "metadata": {
                                "contentMetadataViewModel": {
                                    "metadataRows": [
                                        {
                                            "metadataParts": [
                                                {"text": {"content": "Kanal Zwei"}},
                                                {"text": {"content": "2,5 Mio. Aufrufe"}},
                                                {"text": {"content": "vor 3 Tagen"}},
                                            ]
                                        }
                                    ]
                                }
                            },
                        }
                    },
                    "thumbnail": {
                        "thumbnailViewModel": {
                            "overlays": [
                                {
                                    "thumbnailOverlayBadgeViewModel": {
                                        "thumbnailBadges": [
                                            {"thumbnailBadgeViewModel": {"text": "18:20"}}
                                        ]
                                    }
                                }
                            ]
                        }
                    },
                }
            }
        }
    },
    # Playlists share the lockup shape but are not videos.
    {
        "richItemRenderer": {
            "content": {
                "lockupViewModel": {
                    "contentId": "PLrEnWoR732BDjxq6g0p7g1QhB6r0kiDSd",
                    "metadata": {"lockupMetadataViewModel": {"title": {"content": "Mix"}}},
                }
            }
        }
    },
]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,2 Mio. Aufrufe", 1_200_000),
        ("1.2M views", 1_200_000),
        ("12K views", 12_000),
        ("1.234.567 Aufrufe", 1_234_567),
        ("1,234,567 views", 1_234_567),
        ("3,4 Tsd. Aufrufe", 3_400),
        ("847 Aufrufe", 847),
        ("1.2B views", 1_200_000_000),
        ("次观看 1.2万", 12_000),
    ],
)
def test_view_counts_across_locales(raw, expected):
    assert parse_count(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "vor 2 Tagen", "12:34", "heute", "2 days ago"])
def test_plain_numbers_are_never_views(raw):
    assert parse_count(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"), [("12:34", 754), ("1:02:03", 3723), ("0:45", 45), ("LIVE", None)]
)
def test_duration_labels(raw, expected):
    assert parse_duration_label(raw) == expected


def test_reads_legacy_channel_cards():
    videos = parse_popular_videos(_page(LEGACY_ITEMS, kind="legacy"))

    assert [v.video_id for v in videos] == ["aaaaaaaaaaa", "bbbbbbbbbbb"]
    first = videos[0]
    assert first.title == "Podcast Folge 12"
    assert first.channel == "Kanal Eins"
    assert first.views == 1_234_567
    assert first.duration_seconds == 754
    assert first.published_text == "vor 2 Tagen"
    assert first.as_dict()["watch_url"].endswith("/watch?v=aaaaaaaaaaa")


def test_reads_modern_lockup_cards_and_skips_playlists():
    videos = parse_popular_videos(_page(MODERN_ITEMS, kind="modern"))

    assert [v.video_id for v in videos] == ["ccccccccccc"]
    video = videos[0]
    assert video.title == "Langes Interview"
    assert video.channel == "Kanal Zwei"
    assert video.views == 2_500_000
    assert video.duration_seconds == 1100


def test_page_without_initial_data_is_empty_not_an_error():
    assert parse_popular_videos("<html><body>consent</body></html>") == []


def test_ranking_prefers_views_but_drops_short_sources():
    videos = [
        PopularVideo("shortshort1", "Short", views=9_000_000, duration_seconds=30),
        PopularVideo("midmidmid11", "Mittel", views=200_000, duration_seconds=900),
        PopularVideo("highhighh11", "Favorit", views=1_500_000, duration_seconds=2_400),
        PopularVideo("unknunknk11", "Ohne Länge", views=3_000_000),
    ]

    ranked = rank_by_popularity(videos, min_seconds=600)

    assert [v.video_id for v in ranked] == ["highhighh11", "midmidmid11"]


def test_language_maps_to_the_country_whose_trending_feed_it_reads():
    assert region_for_language("de-DE") == ("de", "DE")
    assert region_for_language("pt-BR") == ("pt", "BR")
    assert region_for_language("xx-YY") == ("xx", "US")


def test_unknown_source_type_fails_loudly():
    with pytest.raises(PopularDiscoveryError):
        discover({"type": "podcast", "value": "x"})
