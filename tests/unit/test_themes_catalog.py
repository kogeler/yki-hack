"""Tests for theme catalog loading and filtering."""

from __future__ import annotations

from pathlib import Path

import pytest

from yki.core.models import Mode
from yki.core.themes import OFFICIAL_YKI_AREAS, ThemeCatalog

THEMES_PATH = Path(__file__).resolve().parents[2] / "content" / "themes.toml"

EXPECTED_OFFICIAL_YKI_AREAS = (
    "Minä ja taustani",
    "Koti ja asuminen",
    "Kauppa ja palvelut",
    "Kulttuuri",
    "Matkustaminen",
    "Terveys ja hyvinvointi",
    "Työ",
    "Ympäristö",
    "Yhteiskunta",
)

REQUIRED_YKI_AREA_TOPIC_IDS = {
    "Minä ja taustani": {
        "greetings.personal_details",
        "greetings.nationality_and_languages",
        "greetings.education_background",
        "greetings.life_story",
        "greetings.identity_and_belonging",
    },
    "Koti ja asuminen": {
        "housing.rooms",
        "housing.types_of_housing",
        "housing.hometown_and_neighborhood",
        "housing.housing_safety",
        "housing.housing_conditions_and_policy",
    },
    "Kauppa ja palvelut": {
        "shopping.grocery_store",
        "shopping.opening_hours",
        "shopping.sizes_weights_and_units",
        "shopping.payment_methods",
        "shopping.insurance_services",
        "shopping.complex_complaints",
    },
    "Kulttuuri": {
        "hobbies.sports",
        "hobbies.music",
        "hobbies.theatre_and_museums",
        "hobbies.finnish_traditions",
        "hobbies.popular_culture_and_advertising",
        "hobbies.religions_and_worldviews",
        "hobbies.cultural_heritage",
    },
    "Matkustaminen": {
        "transport.destination_and_itinerary",
        "transport.accommodation_booking",
        "transport.public_transport",
        "transport.travel_insurance",
        "transport.borders_and_customs",
        "transport.vehicle_rental",
        "transport.lost_luggage_and_theft",
        "transport.work_and_study_visits",
    },
    "Terveys ja hyvinvointi": {
        "health.body_parts",
        "health.doctor_visit",
        "health.emergency",
        "health.mental_health",
        "health.healthy_lifestyle",
        "health.rehabilitation_and_care_instructions",
    },
    "Työ": {
        "work.professions",
        "work.daily_routine_and_hours",
        "work.workplace_language",
        "work.occupational_safety_and_ergonomics",
        "work.career_development",
        "work.trade_unions_and_benefits",
    },
    "Ympäristö": {
        "weather.basic_weather",
        "weather.plants_and_forests",
        "weather.recycling_and_sorting",
        "weather.natural_resources",
        "weather.agriculture",
        "weather.nature_conservation_and_biodiversity",
        "weather.natural_disasters",
    },
    "Yhteiskunta": {
        "official.finland_basic_facts",
        "official.population_and_regions",
        "official.languages_in_finland",
        "work.education_system",
        "official.political_system",
        "official.history_and_society",
        "official.economy_and_public_finance",
        "official.eu_and_globalization",
        "official.justice_and_human_rights",
        "official.equality_and_minorities",
        "official.technology_and_society",
        "official.crime_and_public_safety",
    },
}


@pytest.fixture
def catalog():
    return ThemeCatalog.load(THEMES_PATH)


class TestThemeCatalogLoading:
    def test_loads_successfully(self, catalog):
        assert catalog.total_topics() > 0

    def test_at_least_14_categories(self, catalog):
        assert len(catalog.categories) >= 14

    def test_each_category_has_at_least_8_topics(self, catalog):
        for cat in catalog.categories:
            assert len(cat.topics) >= 8, (
                f"Category '{cat.id}' has only {len(cat.topics)} topics, expected >= 8"
            )

    def test_total_topics_over_100(self, catalog):
        assert catalog.total_topics() >= 100

    def test_categories_ordered(self, catalog):
        orders = [c.order for c in catalog.categories]
        assert orders == sorted(orders)

    def test_topics_have_required_fields(self, catalog):
        for cat in catalog.categories:
            for topic in cat.topics:
                assert topic.id, f"Topic in '{cat.id}' has no id"
                assert topic.name_ru, f"Topic '{topic.id}' has no name_ru"
                assert topic.cefr in ("A1", "A2", "B1", "B2"), (
                    f"Topic '{topic.id}' has invalid cefr: {topic.cefr}"
                )
                assert len(topic.seed_lemmas) >= 3, (
                    f"Topic '{topic.id}' has fewer than 3 seed lemmas"
                )

    def test_all_official_yki_areas_have_one_primary_category(self, catalog):
        area_categories = catalog.yki_area_categories()

        assert OFFICIAL_YKI_AREAS == EXPECTED_OFFICIAL_YKI_AREAS
        assert set(area_categories) == set(OFFICIAL_YKI_AREAS)
        assert len(area_categories) == len(OFFICIAL_YKI_AREAS)

    def test_official_yki_areas_have_representative_topic_coverage(self, catalog):
        assert set(REQUIRED_YKI_AREA_TOPIC_IDS) == set(EXPECTED_OFFICIAL_YKI_AREAS)
        for area, required_topic_ids in REQUIRED_YKI_AREA_TOPIC_IDS.items():
            topics = {topic_id: catalog.get_topic(topic_id) for topic_id in required_topic_ids}
            missing = {topic_id for topic_id, topic in topics.items() if topic is None}
            assert not missing, f"Official YKI area '{area}' is missing topics: {sorted(missing)}"
            assert all("yki" in topic.modes for topic in topics.values() if topic is not None)

    def test_every_official_yki_area_covers_a1_through_b2(self, catalog):
        for area, category in catalog.yki_area_categories().items():
            yki_levels = {topic.cefr for topic in category.topics if "yki" in topic.modes}
            assert yki_levels == {"A1", "A2", "B1", "B2"}, (
                f"Official YKI area '{area}' has incomplete CEFR coverage: {yki_levels}"
            )

    def test_topic_id_format(self, catalog):
        for cat in catalog.categories:
            for topic in cat.topics:
                assert "." in topic.id, f"Topic id '{topic.id}' missing dot separator"
                assert topic.id.startswith(cat.id + "."), (
                    f"Topic '{topic.id}' doesn't start with category '{cat.id}.'"
                )


class TestThemeCatalogFiltering:
    def test_filter_by_yki_mode(self, catalog):
        yki_cats = catalog.get_topics_for_mode(Mode.YKI)
        assert len(yki_cats) >= 14
        assert {category.yki_area_fi for category in yki_cats if category.yki_area_fi} == set(
            OFFICIAL_YKI_AREAS
        )

    def test_filter_by_real_life_mode(self, catalog):
        real_cats = catalog.get_topics_for_mode(Mode.REAL_LIFE)
        # real_life mode may have fewer topics (some are YKI-only)
        assert len(real_cats) >= 10

    def test_yki_only_topics_not_in_real_life(self, catalog):
        real_cats = catalog.get_topics_for_mode(Mode.REAL_LIFE)
        real_topic_ids = {t.id for c in real_cats for t in c.topics}

        for cat in catalog.categories:
            for topic in cat.topics:
                if topic.modes == ["yki"]:
                    assert topic.id not in real_topic_ids

    def test_filter_topic_ids_for_mode_preserves_order(self, catalog):
        topic_ids = [
            "greetings.basic_hello",
            "greetings.formal_address",
            "food.meals",
        ]
        assert catalog.filter_topic_ids_for_mode(topic_ids, Mode.REAL_LIFE) == [
            "greetings.basic_hello",
            "food.meals",
        ]


class TestThemeCatalogLookup:
    def test_get_existing_topic(self, catalog):
        topic = catalog.get_topic("greetings.basic_hello")
        assert topic is not None
        assert topic.name_ru  # has a Russian name

    def test_get_nonexistent_topic(self, catalog):
        assert catalog.get_topic("nonexistent.topic") is None

    def test_seed_lemmas_no_duplicates(self, catalog):
        for cat in catalog.categories:
            for topic in cat.topics:
                assert len(topic.seed_lemmas) == len(set(topic.seed_lemmas)), (
                    f"Topic '{topic.id}' has duplicate seed_lemmas"
                )

    def test_seed_lemmas_not_empty_strings(self, catalog):
        for cat in catalog.categories:
            for topic in cat.topics:
                for lemma in topic.seed_lemmas:
                    assert lemma.strip(), f"Topic '{topic.id}' has empty seed_lemma"


class TestThemeCatalogSearch:
    def test_search_by_russian_name(self, catalog):
        results = catalog.search("приветств")
        assert len(results) > 0

    def test_search_by_lemma(self, catalog):
        results = catalog.search("hei")
        assert len(results) > 0

    def test_search_no_results(self, catalog):
        results = catalog.search("xyznonexistent12345")
        assert len(results) == 0
