"""The ``ontologyRefs`` interop annotation on a block's presentation.

An annotation, not a rule: it names the external ontology term a type corresponds to
(MovieLabs OMC ``omc:``, EBUCorePlus ``ec:``), rides the presentation block to the type
catalogs, and is read by nothing that enforces anything. What IS enforced is its shape,
at the request edge, because a chip that renders an IRI or a paragraph is worse than no
chip.

"""

from __future__ import annotations

import pytest
from domain.presentation import Presentation, type_presentation_fields_present
from pydantic import ValidationError as PydanticValidationError

from models import BlockPresentationRequest


class TestTheRequestEdge:
    def test_curies_are_accepted_and_reach_the_domain_record(self):
        parsed = BlockPresentationRequest.model_validate(
            {"ontologyRefs": ["omc:NarrativeLocation", "ec:Location"]}
        )
        record = Presentation(**parsed.model_dump())
        assert record.ontology_refs == ["omc:NarrativeLocation", "ec:Location"]

    @pytest.mark.parametrize(
        "bad",
        [
            "NarrativeLocation",  # no prefix
            "OMC:NarrativeLocation",  # prefix must be lower-case
            "omc:Narrative Location",  # whitespace
            "https://movielabs.com/omc#NarrativeLocation",  # an IRI, not a CURIE
            "omc:",  # no local name
        ],
    )
    def test_anything_that_is_not_a_curie_is_refused(self, bad):
        with pytest.raises(PydanticValidationError):
            BlockPresentationRequest.model_validate({"ontologyRefs": [bad]})

    def test_the_list_is_bounded(self):
        with pytest.raises(PydanticValidationError):
            BlockPresentationRequest.model_validate(
                {"ontologyRefs": [f"omc:T{i}" for i in range(9)]}
            )


class TestItIsNotATypeDefault:
    def test_a_relationship_block_may_carry_it(self):
        """SCHEMA-026 fences the type-default fields only; this is block rendering."""
        assert type_presentation_fields_present(Presentation(ontology_refs=["omc:Depiction"])) == []
