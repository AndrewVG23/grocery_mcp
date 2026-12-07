from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from grocery_mcp.models import (
    GroceryItem,
    ProductMatch,
    RetailerId,
    RetailerLocation,
    ScheduleRequest,
    TemplateRequest,
)
from grocery_mcp.providers.base import ProviderError, RetailerProvider
from grocery_mcp.schedule import next_occurrence
from grocery_mcp.services.shopping_lists import ShoppingListService


class StubProvider(RetailerProvider):
    retailer = RetailerId.KETTLE_RANGE

    async def locations(self):
        return [
            RetailerLocation(
                id="test",
                retailer=self.retailer,
                name="Test Store",
                storefront_url="https://example.test/store",
            )
        ]

    async def search(self, item, location_id=None, limit=5):
        return [
            ProductMatch(
                retailer=self.retailer,
                location_id=location_id or "test",
                requested_item=item,
                product_id="1",
                name=f"Matched {item.name}",
                product_url="https://example.test/product/1",
                confidence=0.95,
                available=True,
            )
        ]


def test_next_sunday_morning_in_chicago():
    before = datetime(2026, 12, 6, 14, 59, tzinfo=UTC)
    upcoming = next_occurrence("Sunday", "09:00", "America/Chicago", before)
    assert upcoming == datetime(2026, 12, 6, 15, 0, tzinfo=UTC)

    on_the_dot = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    following = next_occurrence("sunday", "09:00", "America/Chicago", on_the_dot)
    assert following == datetime(2026, 12, 13, 15, 0, tzinfo=UTC)


def test_bad_schedule_clock_is_rejected():
    with pytest.raises(ValueError):
        next_occurrence("sunday", "9am", "America/Chicago")


async def test_weekly_schedule_refreshes_links_without_checkout():
    service = ShoppingListService({RetailerId.KETTLE_RANGE: StubProvider()})
    template = await service.create_template(
        TemplateRequest(
            name="Sunday shop",
            retailer=RetailerId.KETTLE_RANGE,
            location_id="test",
            items=[GroceryItem(name="ground beef")],
        )
    )
    schedule = await service.create_schedule(
        ScheduleRequest(
            template_id=template.id,
            name="Sunday morning",
            weekday="sunday",
            time="09:00",
        )
    )

    assert schedule.enabled is True
    assert await service.run_due_schedules(schedule.next_run_at - timedelta(minutes=1)) == []

    finished = await service.run_due_schedules(schedule.next_run_at + timedelta(minutes=1))
    assert len(finished) == 1
    assert finished[0].last_handoff_id
    assert finished[0].last_error is None
    assert finished[0].next_run_at == schedule.next_run_at + timedelta(days=7)
    handoff = await service.get_handoff(finished[0].last_handoff_id)
    assert handoff is not None
    assert handoff.cart_prefilled is False


async def test_cancelled_schedule_does_not_run():
    service = ShoppingListService({RetailerId.KETTLE_RANGE: StubProvider()})
    template = await service.create_template(
        TemplateRequest(
            name="Sunday shop",
            retailer=RetailerId.KETTLE_RANGE,
            location_id="test",
            items=[GroceryItem(name="ground beef")],
        )
    )
    schedule = await service.create_schedule(
        ScheduleRequest(
            template_id=template.id,
            name="Sunday morning",
            weekday="sunday",
            time="09:00",
        )
    )
    cancelled = await service.cancel_schedule(schedule.id)
    assert cancelled is not None
    assert cancelled.enabled is False
    assert await service.run_due_schedules(schedule.next_run_at + timedelta(days=1)) == []


async def test_unknown_template_cannot_be_scheduled():
    service = ShoppingListService({RetailerId.KETTLE_RANGE: StubProvider()})
    with pytest.raises(ProviderError):
        await service.create_schedule(
            ScheduleRequest(
                template_id="missing",
                name="Sunday morning",
                weekday="sunday",
                time="09:00",
            )
        )
