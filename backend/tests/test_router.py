"""상황 사전이 못 알아들은 질문을 담보로 보내는 분류기."""
from shellcore.catalog import load_rules
from shellcore.ontology import expand_query_concepts
from shellcore.router import Router, grams, load_router


def test_model_topics_all_map_to_known_families():
    rules, r = load_rules(), load_router()
    assert r is not None
    for t in r.classes:
        if t != "none":
            fams = rules["router_topics"][t]
            assert fams and all(f in rules["families"] for f in fams), t


def test_routed_coverage_is_conditional_not_primary():
    e = expand_query_concepts("집에 불이 나서 가구가 다 타버렸어요")
    assert e["routed_families"] == ["화재손해"] and "화재손해" in e["extra_families"] and not e["primary_families"]


def test_dictionary_match_is_not_overridden():
    e = expand_query_concepts("계단에서 넘어져 발목이 부러져 깁스를 했습니다")
    assert e["matched_scenarios"] and e["routed_families"] == []


def test_injury_words_swap_illness_twin():
    e = expand_query_concepts("계단에서 굴러 며칠 누워 있었는데 하루에 얼마씩 나오나요")
    assert not any(f.startswith("질병") for f in e["routed_families"])


def test_unrelated_question_is_not_routed():
    for q in ("오늘 저녁 뭐 먹지", "환율 얼마야", "넷플릭스 볼만한 거"):
        assert expand_query_concepts(q)["routed_families"] == []


def test_router_can_be_turned_off(monkeypatch):
    load_router.cache_clear()
    monkeypatch.setenv("PNUT_ROUTER", "0")
    try:
        assert load_router() is None
        assert expand_query_concepts("집에 불이 나서 가구가 다 타버렸어요")["routed_families"] == []
    finally:
        load_router.cache_clear()


def test_scores_sum_to_one_and_unknown_text_is_safe():
    r = load_router()
    assert abs(sum(r.scores("허리 수술").values()) - 1) < 1e-6
    assert isinstance(r, Router) and r.topics("☆☆☆") in ([], r.topics(""))
    assert grams("골절 A1") and " " not in grams("골절")


def test_router_none_majority_skips_free_word_search():
    """«해당 없음»에 과반을 준 질문은 낱말이 특약 이름과 우연히 맞아도 카드 검색으로 보내지 않는다."""
    q = "김치찌개 맛있게 끓이는 법"
    assert load_router().none_prob(q) >= load_rules()["free_words"]["router_none_gate"]
    e = expand_query_concepts(q)
    assert e["free_words"] == [] and e["hidden_families"] == []


def test_router_unsure_keeps_free_word_search():
    """분류기가 «해당 없음»을 확신하지 못한 일상 질문(fallback dev p37)은 예전처럼 낱말 검색으로 넘긴다."""
    q = "자궁에 혹이 있어서 초음파로 태웠어요"
    r = load_router()
    assert not r.topics(q) and r.none_prob(q) < load_rules()["free_words"]["router_none_gate"]
    assert expand_query_concepts(q)["free_words"]


def test_router_none_majority_skips_homonym_scenario():
    """«해당 없음»이 과반이면 동음이의어 상황 매칭도 거절한다."""
    q = "화상 회의 할 때 내 목소리가 울려요 어떻게 해요"
    assert load_router().none_prob(q) >= 0.5
    e = expand_query_concepts(q)
    assert e["free_words"] == [] and e["matched_scenarios"] == [] and e["hidden_families"] == []


def test_router_rejects_narrow_none_gap():
    """1위 확률이 none과 격차가 작으면(min_none_gap 미만) 추천하지 않는다."""
    r = load_router()
    q = "간병 다룬 소설로 독후감 써야 하는데 책 추천"
    assert r.topics(q) == []
