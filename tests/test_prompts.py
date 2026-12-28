"""Prompt behavior and composition."""

from __future__ import annotations

import pytest

from homebox_companion.ai.prompts import (
    build_critical_constraints,
    build_extended_fields_schema,
    build_item_schema,
    build_language_instruction,
    build_naming_examples,
    build_tag_prompt,
)
from homebox_companion.tools.vision.prompts import build_detection_system_prompt, build_multi_image_system_prompt

# All tests in this module are pure unit tests
pytestmark = pytest.mark.unit


class TestBuildItemSchema:
    """Test item schema generation."""

    def test_default_contains_required_fields(self) -> None:
        """Schema should contain name, quantity, description, tagIds."""
        result = build_item_schema({})

        assert "name: string" in result
        assert "quantity: integer" in result
        assert "description: string" in result
        assert "tagIds: array" in result

        assert "Title Case" in result
        assert ">= 1" in result
        assert "max 1000" in result

    def test_with_customizations_replaces_defaults_inline(self) -> None:
        """Custom instructions should replace defaults inline, not append."""
        customizations = {
            "name": "CUSTOM: Brand first",
            "description": "CUSTOM: Only defects",
            "quantity": "CUSTOM: Count carefully",
        }

        result = build_item_schema(customizations)

        # Custom instructions should be present
        assert "CUSTOM: Brand first" in result
        assert "CUSTOM: Only defects" in result
        assert "CUSTOM: Count carefully" in result

        # Should use custom instructions, not default fallbacks
        assert "Title Case" not in result
        assert "condition/attributes" not in result

    def test_partial_customizations_keeps_other_defaults(self) -> None:
        """Only customized fields should be replaced."""
        customizations = {
            "name": "CUSTOM: Name instruction",
        }

        result = build_item_schema(customizations)

        fields = {line.split(":")[0]: line for line in result.splitlines() if line.startswith("- ")}
        assert "CUSTOM: Name instruction" in fields["- name"]
        assert "Title Case" not in result
        assert ">= 1" in fields["- quantity"]
        assert "max 1000" in fields["- description"]


class TestBuildNamingExamples:
    """Test naming examples generation."""

    def test_default_contains_examples(self) -> None:
        """Should contain naming examples."""
        result = build_naming_examples({})

        assert "USER NAMING PREFERENCE" not in result
        assert "Examples:" in result
        assert "Ball Bearing" in result or "LED Strip" in result

    def test_with_user_preference_adds_override_section(self) -> None:
        """User naming preference should add USER NAMING PREFERENCE section."""
        customizations = {
            "name": "Always put brand name first",
        }

        result = build_naming_examples(customizations)

        assert "USER NAMING PREFERENCE" in result
        assert "takes priority" in result
        assert "Always put brand name first" in result

    def test_with_custom_examples_uses_them(self) -> None:
        """Custom examples should replace default examples."""
        custom_examples = '"Example One", "Example Two", "Example Three"'
        customizations = {
            "naming_examples": custom_examples,
        }

        result = build_naming_examples(customizations)

        assert "Example One" in result
        assert "Example Two" in result
        assert "Example Three" in result


class TestBuildExtendedFieldsSchema:
    """Test extended fields schema generation."""

    def test_contains_all_optional_fields(self) -> None:
        """Schema should list all extended fields."""
        result = build_extended_fields_schema({})

        assert "manufacturer:" in result
        assert "modelNumber:" in result
        assert "serialNumber:" in result
        assert "purchasePrice:" in result
        assert "purchaseFrom:" in result
        assert "notes:" in result

        assert "brand name when visible" in result
        assert "product code when visible" in result

    def test_with_customizations_replaces_inline(self) -> None:
        """Custom instructions should replace defaults inline."""
        customizations = {
            "manufacturer": "CUSTOM: Extract brand from logos",
            "notes": "CUSTOM: Storage recommendations",
        }

        result = build_extended_fields_schema(customizations)

        # Custom instructions present
        assert "CUSTOM: Extract brand from logos" in result
        assert "CUSTOM: Storage recommendations" in result

        # Should use custom instructions, not default fallbacks
        assert "brand name when visible" not in result
        assert "ONLY for defects" not in result


class TestBuildCriticalConstraints:
    """Test critical constraints generation."""

    def test_normal_mode_contains_combination_rules(self) -> None:
        """Normal mode should have rules about combining identical items."""
        result = build_critical_constraints(single_item=False)

        assert "RULES:" in result
        assert "Combine identical" in result or "identical objects" in result
        assert "Separate" in result or "different items" in result
        assert "Do NOT guess" in result

    def test_single_item_mode_enforces_one_item(self) -> None:
        """Single item mode should enforce treating everything as one item."""
        result = build_critical_constraints(single_item=True)

        assert "CRITICAL:" in result
        assert "ONE item" in result
        assert "Do NOT separate" in result or "NOT separate" in result

        assert "not guess" in result.lower()


class TestBuildTagPrompt:
    """Test tag assignment prompt generation."""

    def test_with_tags_lists_all_with_ids(self) -> None:
        """Should list all tags with their IDs."""
        tags = [
            {"id": "tag-1", "name": "Electronics"},
            {"id": "tag-2", "name": "Tools"},
            {"id": "tag-3", "name": "Hardware"},
        ]

        result = build_tag_prompt(tags)

        assert "Electronics" in result
        assert "tag-1" in result
        assert "Tools" in result
        assert "tag-2" in result
        assert "Hardware" in result
        assert "tag-3" in result

    def test_with_no_tags_says_none_available(self) -> None:
        """With no tags, should indicate none available."""
        result_none = build_tag_prompt(None)
        result_empty = build_tag_prompt([])

        assert "No tags" in result_none
        assert "omit tagIds" in result_none
        assert "No tags" in result_empty

    def test_filters_invalid_tags(self) -> None:
        """Should filter out tags missing id or name."""
        tags = [
            {"id": "tag-1", "name": "Valid"},
            {"id": "", "name": "No ID"},
            {"id": "tag-3", "name": ""},
            {},
        ]

        result = build_tag_prompt(tags)

        assert "Valid" in result
        assert "tag-1" in result
        # Invalid tags should not appear
        assert "No ID" not in result


@pytest.mark.parametrize("language", [None, "English", "  eNgLiSh  "])
def test_default_language_needs_no_instruction(language):
    assert build_language_instruction(language) == ""


@pytest.mark.parametrize("build_prompt", [build_detection_system_prompt, build_multi_image_system_prompt])
def test_detection_prompt_keeps_localized_values_and_stable_json_keys(build_prompt):
    prompt = build_prompt(output_language="Spanish", field_preferences={"name": "Brand first"})
    assert "Spanish" in prompt
    assert "field names" in prompt and "in English" in prompt
    assert "Brand first" in prompt and "Title Case" not in prompt
    assert prompt.index("Do NOT guess") < prompt.index("name: string")
    assert "manufacturer:" not in prompt
    assert "manufacturer:" in build_prompt(extract_extended_fields=True)


def test_unmerge_respects_custom_naming_without_losing_default_detail():
    from homebox_companion.core.field_preferences import DEFAULT_ITEM_NAME
    from homebox_companion.tools.vision.prompts import build_discriminatory_system_prompt

    default = build_discriminatory_system_prompt(tags=[], field_preferences={"name": DEFAULT_ITEM_NAME})
    custom = build_discriminatory_system_prompt(tags=[], field_preferences={"name": "Only use the catalog code"})
    assert "Include size, color, brand, model in names" in default
    assert "Only use the catalog code" in custom
    assert "Include size, color, brand, model in names" not in custom
