"""Tests for Paperless Plus metadata extraction."""

import uuid

import pytest

from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.models import Document
from documents.models import WorkflowAction
from paperless_plus.metadata.executor import execute_metadata_action

pytestmark = pytest.mark.django_db


@pytest.fixture
def document():
    return Document.objects.create(
        title="Original title",
        content=(
            "Confirmation de paiement\n"
            "Montant crédité : 1.792,35 EUR\n"
            "Reference : ABC12345"
        ),
        mime_type="application/pdf",
        checksum=uuid.uuid4().hex,
    )


@pytest.fixture
def amount_field():
    return CustomField.objects.create(
        name="Payment amount",
        data_type=CustomField.FieldDataType.MONETARY,
    )


@pytest.fixture
def action(amount_field):
    return WorkflowAction.objects.create(
        type=WorkflowAction.WorkflowActionType.EXTRACT_METADATA,
        metadata_overwrite_existing=False,
        metadata_rules=[
            {
                "name": "amount",
                "label": "Payment amount",
                "pattern": r"Montant crédité\s*:\s*([\d.,]+)",
                "target": "custom_field",
                "field_id": amount_field.pk,
                "transform": "monetary",
                "currency": "EUR",
                "enabled": True,
                "required": True,
            },
        ],
    )


def test_extract_monetary(document, amount_field, action):
    assert execute_metadata_action(action, document)

    instance = CustomFieldInstance.objects.get(
        document=document,
        field=amount_field,
    )

    assert instance.value == "EUR1792.35"


def test_repeated_execution(document, amount_field, action):
    assert execute_metadata_action(action, document)
    assert not execute_metadata_action(action, document)

    assert (
        CustomFieldInstance.objects.filter(
            document=document,
            field=amount_field,
        ).count()
        == 1
    )


def test_preserve_existing(document, amount_field, action):
    instance = CustomFieldInstance.objects.create(
        document=document,
        field=amount_field,
        value_monetary="EUR100.00",
    )

    assert not execute_metadata_action(action, document)

    instance.refresh_from_db()

    assert instance.value == "EUR100.00"


def test_overwrite_existing(document, amount_field, action):
    instance = CustomFieldInstance.objects.create(
        document=document,
        field=amount_field,
        value_monetary="EUR100.00",
    )

    action.metadata_overwrite_existing = True

    assert execute_metadata_action(action, document)

    instance.refresh_from_db()

    assert instance.value == "EUR1792.35"


def test_required_rule_missing(document, amount_field, action):
    document.content = "Document without payment amount"

    assert not execute_metadata_action(action, document)

    assert not CustomFieldInstance.objects.filter(
        document=document,
        field=amount_field,
    ).exists()


def test_invalid_amount(document, amount_field, action):
    document.content = "Montant crédité : 1.2.3 EUR"

    assert not execute_metadata_action(action, document)

    assert not CustomFieldInstance.objects.filter(
        document=document,
        field=amount_field,
    ).exists()


def test_extract_title(document, action):
    action.metadata_overwrite_existing = True

    action.metadata_rules = [
        {
            "name": "reference",
            "pattern": r"Reference\s*:\s*(\w+)",
            "target": "title",
            "transform": "text",
            "prefix": "Payment ",
            "required": True,
        },
    ]

    assert execute_metadata_action(action, document)

    assert document.title == "Payment ABC12345"


def test_preserve_title(document, action):
    action.metadata_rules = [
        {
            "name": "reference",
            "pattern": r"Reference\s*:\s*(\w+)",
            "target": "title",
            "transform": "text",
            "required": True,
        },
    ]

    assert not execute_metadata_action(action, document)

    assert document.title == "Original title"
