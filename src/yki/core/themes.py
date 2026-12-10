"""Theme catalog loader from TOML file."""

from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from yki.core.models import Mode

# Default catalog path relative to project root
DEFAULT_THEMES_PATH = Path(__file__).parent.parent.parent.parent / "content" / "themes.toml"
LOGGER = logging.getLogger(__name__)

OFFICIAL_YKI_AREAS = (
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


@dataclass
class Topic:
    id: str
    name_ru: str
    cefr: str = "A1"
    modes: list[str] = field(default_factory=lambda: ["yki", "real_life"])
    seed_lemmas: list[str] = field(default_factory=list)
    seed_vector: list[str] = field(default_factory=list)


@dataclass
class Category:
    id: str
    name_ru: str
    order: int = 0
    topics: list[Topic] = field(default_factory=list)
    yki_area_fi: str | None = None


class ThemeCatalog:
    """Loads and queries the theme catalog."""

    def __init__(self, categories: list[Category]) -> None:
        self._categories = sorted(categories, key=lambda c: c.order)
        self._topic_index: dict[str, Topic] = {}
        for cat in self._categories:
            for topic in cat.topics:
                self._topic_index[topic.id] = topic

    @classmethod
    def load(cls, path: Path | None = None) -> ThemeCatalog:
        """Load the catalog from a TOML file."""
        path = path or DEFAULT_THEMES_PATH
        LOGGER.debug("Loading theme catalog path=%s", path)
        with open(path, "rb") as f:
            data = tomllib.load(f)

        categories = []
        for cat_data in data.get("category", []):
            topics = []
            for topic_data in cat_data.get("topic", []):
                topics.append(
                    Topic(
                        id=topic_data["id"],
                        name_ru=topic_data["name_ru"],
                        cefr=topic_data.get("cefr", "A1"),
                        modes=topic_data.get("modes", ["yki", "real_life"]),
                        seed_lemmas=topic_data.get("seed_lemmas", []),
                        seed_vector=topic_data.get(
                            "seed_vector",
                            topic_data.get("seed_lemmas", []),
                        ),
                    )
                )
            categories.append(
                Category(
                    id=cat_data["id"],
                    name_ru=cat_data["name_ru"],
                    order=cat_data.get("order", 0),
                    topics=topics,
                    yki_area_fi=cat_data.get("yki_area_fi"),
                )
            )
        catalog = cls(categories)
        LOGGER.info(
            "Theme catalog loaded categories=%d topics=%d",
            len(catalog.categories),
            catalog.total_topics(),
        )
        return catalog

    @property
    def categories(self) -> list[Category]:
        return self._categories

    def get_topic(self, topic_id: str) -> Topic | None:
        return self._topic_index.get(topic_id)

    def yki_area_categories(self) -> dict[str, Category]:
        """Return the primary catalog category for each declared official YKI area."""
        result: dict[str, Category] = {}
        for category in self._categories:
            area = category.yki_area_fi
            if area is None:
                continue
            if area in result:
                raise ValueError(f"Duplicate primary category for YKI area: {area}")
            result[area] = category
        return result

    def get_topics_for_mode(self, mode: Mode) -> list[Category]:
        """Return categories filtered to topics available in the given mode."""
        result = []
        for cat in self._categories:
            filtered = [t for t in cat.topics if mode.value in t.modes]
            if filtered:
                result.append(
                    Category(
                        id=cat.id,
                        name_ru=cat.name_ru,
                        order=cat.order,
                        topics=filtered,
                        yki_area_fi=cat.yki_area_fi,
                    )
                )
        return result

    def topic_ids_for_mode(self, mode: Mode) -> set[str]:
        """Return all topic IDs available in the given mode."""
        return {
            topic.id for category in self.get_topics_for_mode(mode) for topic in category.topics
        }

    def filter_topic_ids_for_mode(self, topic_ids: list[str], mode: Mode) -> list[str]:
        """Keep only topic IDs available in the given mode, preserving input order."""
        allowed = self.topic_ids_for_mode(mode)
        return [topic_id for topic_id in topic_ids if topic_id in allowed]

    def search(self, keyword: str) -> list[Topic]:
        """Search topics by keyword in Russian name or lemmas."""
        keyword = keyword.lower()
        results = []
        for topic in self._topic_index.values():
            if (
                keyword in topic.name_ru.lower()
                or keyword in topic.id.lower()
                or any(keyword in lemma.lower() for lemma in topic.seed_lemmas)
                or any(keyword in hint.lower() for hint in topic.seed_vector)
            ):
                results.append(topic)
        return results

    def total_topics(self) -> int:
        return len(self._topic_index)
