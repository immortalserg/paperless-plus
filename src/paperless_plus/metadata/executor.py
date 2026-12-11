"""Native metadata extraction for Paperless Plus workflows."""

import logging
import math

from django.core.exceptions import ValidationError
from django.db import transaction
from rest_framework import serializers

from documents.models import Correspondent
from documents.models import CustomField
from documents.models import CustomFieldInstance
from documents.permissions import restrict_queryset_to_owner_visible

from paperless_plus.metadata.rules import extract_rules

logger = logging.getLogger("paperless_plus.metadata")


def validate_field_value(field, value):
    """Validate and convert a captured value to its native type."""

    from documents.serialisers import CustomFieldInstanceSerializer

    data_type = field.data_type
    types = CustomField.FieldDataType

    if data_type == types.DOCUMENTLINK:
        raise ValueError("Document links are not supported")

    if data_type == types.INT:
        value = serializers.IntegerField().to_internal_value(value)

    elif data_type == types.FLOAT:
        value = serializers.FloatField().to_internal_value(value)

        if not math.isfinite(value):
            raise ValueError("Non-finite numbers are not supported")

    elif data_type == types.BOOL:
        value = serializers.BooleanField().to_internal_value(value)

    validator = CustomFieldInstanceSerializer(
        data={"field": field.pk, "value": value},
    )

    validator.is_valid(raise_exception=True)

    value = validator.validated_data["value"]

    storage_name = CustomFieldInstance.get_value_field_name(
        field.data_type,
    )

    model_field = CustomFieldInstance._meta.get_field(storage_name)

    return model_field.clean(value, None)


def resolve_correspondent(document, name):
    """Resolve an existing correspondent visible to the document owner."""

    queryset = restrict_queryset_to_owner_visible(
        Correspondent.objects.filter(name__iexact=name),
        document.owner,
        "view_correspondent",
    )

    matches = list(queryset.order_by("pk")[:2])

    if len(matches) != 1:
        raise ValueError("Correspondent missing or ambiguous")

    return matches[0]


def execute_metadata_action(action, document, logging_group=None):
    """Extract metadata without saving the shared Document instance."""

    if document.pk is None:
        return False

    if document.root_document_id is not None:
        return False

    content = document.get_effective_content()

    if not content:
        return False

    mappings = extract_rules(content, action.metadata_rules)

    if not mappings:
        return False

    overwrite = action.metadata_overwrite_existing
    pending = []

    for mapping in mappings:
        target = mapping["target"]
        value = mapping["value"]

        try:
            if target == "title":
                if document.title and not overwrite:
                    continue

                title_field = document._meta.get_field("title")
                value = title_field.clean(value, document)

                pending.append(("title", None, value))

            elif target == "correspondent":
                if document.correspondent_id and not overwrite:
                    continue

                correspondent = resolve_correspondent(document, value)

                pending.append(
                    ("correspondent", None, correspondent),
                )

            elif target == "custom_field":
                field = CustomField.objects.get(
                    pk=mapping["field_id"],
                )

                value = validate_field_value(field, value)

                pending.append(("custom_field", field, value))

        except (
            ValueError,
            ValidationError,
            serializers.ValidationError,
            CustomField.DoesNotExist,
        ):
            logger.warning(
                "Metadata rule could not be applied",
                extra={"group": logging_group},
            )

            if mapping["required"]:
                return False

    changed = False
    document_updates = {}

    with transaction.atomic():
        for target, field, value in pending:

            if target == "custom_field":
                instance = (
                    CustomFieldInstance.global_objects
                    .select_for_update()
                    .filter(document=document, field=field)
                    .first()
                )

                storage_name = (
                    CustomFieldInstance.get_value_field_name(
                        field.data_type,
                    )
                )

                if instance is not None:
                    if instance.deleted_at is not None:
                        continue

                    current = getattr(instance, storage_name)

                    if current not in (None, "") and not overwrite:
                        continue

                    if current == value:
                        continue

                    setattr(instance, storage_name, value)
                    instance.save()

                else:
                    CustomFieldInstance.objects.create(
                        document=document,
                        field=field,
                        **{storage_name: value},
                    )

                changed = True

            else:
                current = document_updates.get(
                    target,
                    getattr(document, target),
                )

                if current and not overwrite:
                    continue

                if current != value:
                    document_updates[target] = value

    for target, value in document_updates.items():
        setattr(document, target, value)
        changed = True

    return changed
