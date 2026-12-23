from lol_game_data_snapshot.catalog import prime_aliases


def test_shared_archive_requires_matching_numeric_and_content_ids() -> None:
    # 16.24 LCU 02E01938AE89B069，Jade_Wukong 的别名无法由 MonkeyKing 拼接得到。
    wukong = {"id": 62, "alias": "MonkeyKing", "contentId": "fdb8b34a-6480-4af7-b81d-300fc22131ea"}
    jade = {
        "id": 60062,
        "alias": "Jade_Wukong",
        "relatedPrimeItemId": 62,
        "relatedPrimeContentId": "fdb8b34a-6480-4af7-b81d-300fc22131ea",
    }
    assert prime_aliases([jade, wukong])["Jade_Wukong"] == "MonkeyKing"
    for conflict in ({"relatedPrimeItemId": 1}, {"relatedPrimeContentId": None}):
        assert prime_aliases([wukong, jade | conflict])["Jade_Wukong"] == "Jade_Wukong"
