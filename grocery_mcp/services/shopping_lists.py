"""Shopping-list normalization and retailer handoff orchestration."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from grocery_mcp.database import (
    list_schedules as load_schedules,
)
from grocery_mcp.database import (
    list_templates as load_templates,
)
from grocery_mcp.database import (
    load_handoff,
    load_template,
    save_handoff,
    save_schedule,
    save_template,
)
from grocery_mcp.directory_pages import public_host
from grocery_mcp.models import (
    CheckoutLine,
    GroceryCheckout,
    GroceryHandoff,
    GroceryItem,
    GroceryOrderTemplate,
    GrocerySchedule,
    HandoffRequest,
    ItemResult,
    RetailerId,
    RetailerLocation,
    ScheduleRequest,
    TemplateRequest,
    browser_cart_session,
)
from grocery_mcp.outpost_checkout import save_outpost_cart, save_outpost_session, shop_checkout_path
from grocery_mcp.providers import KettleRangeProvider, OutpostProvider
from grocery_mcp.providers.base import ProviderError, RetailerProvider
from grocery_mcp.schedule import following_week, next_occurrence


def normalize_items(items: list[GroceryItem]) -> list[GroceryItem]:
    """Merge exact duplicate requests while preserving input order."""
    merged: OrderedDict[tuple[str, str | None, str | None, str | None], GroceryItem] = (
        OrderedDict()
    )
    for item in items:
        key = (
            item.name.casefold(),
            item.unit.casefold() if item.unit else None,
            item.brand.casefold() if item.brand else None,
            item.notes.casefold() if item.notes else None,
        )
        if key in merged:
            existing = merged[key]
            merged[key] = existing.model_copy(
                update={"quantity": round(existing.quantity + item.quantity, 3)}
            )
        else:
            merged[key] = item
    return list(merged.values())


class ShoppingListService:
    def __init__(
        self,
        providers: dict[RetailerId, RetailerProvider] | None = None,
    ) -> None:
        self.providers = providers or {
            RetailerId.KETTLE_RANGE: KettleRangeProvider(),
            RetailerId.OUTPOST: OutpostProvider(),
        }
        self._handoffs: dict[str, GroceryHandoff] = {}
        self._templates: dict[str, GroceryOrderTemplate] = {}
        self._schedules: dict[str, GrocerySchedule] = {}

    async def retailers(self) -> list[RetailerLocation]:
        locations: list[RetailerLocation] = []
        for provider in self.providers.values():
            locations.extend(await provider.locations())
        return locations

    async def search(
        self,
        retailer: RetailerId,
        item: GroceryItem,
        location_id: str | None = None,
        limit: int = 5,
    ):
        provider = self.providers.get(retailer)
        if provider is None:
            raise ProviderError(f"Unsupported retailer: {retailer}")
        return await provider.search(item, location_id=location_id, limit=limit)

    async def create_handoff(self, request: HandoffRequest) -> GroceryHandoff:
        provider = self.providers.get(request.retailer)
        if provider is None:
            raise ProviderError(f"Unsupported retailer: {request.retailer}")

        locations = await provider.locations()
        if not locations:
            raise ProviderError(f"No locations configured for {request.retailer}")
        location = next(
            (candidate for candidate in locations if candidate.id == request.location_id),
            locations[0],
        )
        if request.location_id and location.id != request.location_id:
            raise ProviderError(
                f"Unknown {request.retailer.value} location: {request.location_id}"
            )

        session = browser_cart_session(request.retailer)
        warnings = [session.note]
        normalized = normalize_items(request.items)

        async def resolve_item(item: GroceryItem) -> ItemResult:
            try:
                matches = await provider.search(item, location_id=location.id, limit=5)
            except ProviderError as exc:
                return ItemResult(item=item, warning=str(exc))
            if not matches:
                return ItemResult(item=item, warning="No matching products were found.")

            best, *alternatives = matches
            warning = None
            if best.confidence < 0.6:
                warning = "The best match has low confidence; review alternatives."
            if best.available is False:
                warning = "The best match is currently marked out of stock."
            return ItemResult(
                item=item,
                match=best,
                alternatives=alternatives[:3],
                warning=warning,
            )

        results = list(await asyncio.gather(*(resolve_item(item) for item in normalized)))

        handoff = GroceryHandoff(
            id=str(uuid4()),
            retailer=request.retailer,
            location=location,
            results=results,
            storefront_url=location.storefront_url,
            browser_cart_session=session,
            warnings=warnings,
        )
        self._handoffs[handoff.id] = handoff
        await save_handoff(handoff.id, handoff.model_dump(mode="json"))
        return handoff

    async def start_checkout(self, request: HandoffRequest) -> GroceryCheckout:
        """Start a cart the shopper pays for on the retailer site."""
        if request.retailer not in {RetailerId.KETTLE_RANGE, RetailerId.OUTPOST}:
            raise ProviderError(f"Unsupported retailer: {request.retailer}")
        provider = self.providers.get(request.retailer)
        if provider is None:
            raise ProviderError(f"Unsupported retailer: {request.retailer}")

        locations = await provider.locations()
        if not locations:
            raise ProviderError(f"No locations configured for {request.retailer}")
        location = next(
            (candidate for candidate in locations if candidate.id == request.location_id),
            locations[0],
        )
        if request.location_id and location.id != request.location_id:
            raise ProviderError(
                f"Unknown {request.retailer.value} location: {request.location_id}"
            )

        normalized = normalize_items(request.items)

        async def resolve_item(item: GroceryItem) -> ItemResult:
            try:
                matches = await provider.search(item, location_id=location.id, limit=5)
            except ProviderError as exc:
                return ItemResult(item=item, warning=str(exc))
            if not matches:
                return ItemResult(item=item, warning="No matching products were found.")
            best = next((match for match in matches if match.available is not False), None)
            if best is None:
                return ItemResult(
                    item=item,
                    match=matches[0],
                    warning="The best match is currently marked out of stock.",
                )
            return ItemResult(item=item, match=best)

        results = list(await asyncio.gather(*(resolve_item(item) for item in normalized)))
        cart_lines = []
        unmatched: list[str] = []
        for result in results:
            match = result.match
            if match is None or not match.product_id or match.available is False:
                unmatched.append(result.item.name)
                continue
            cart_lines.append(
                {
                    "store_product_id": match.product_id,
                    "quantity": result.item.quantity,
                    "requested_name": result.item.name,
                    "product_name": match.name,
                    "price": match.price,
                    "price_text": match.price_text,
                }
            )
        if not cart_lines:
            raise ProviderError("Nothing in stock matched this list.")

        if request.retailer is RetailerId.KETTLE_RANGE:
            start_cart = getattr(provider, "start_pickup_cart", None)
            if start_cart is None:
                raise ProviderError(f"Unsupported retailer: {request.retailer}")
            cart = await start_cart(location.id, cart_lines)
            unmatched.extend(cart["skipped"])
            return GroceryCheckout(
                retailer=request.retailer,
                location=location,
                checkout_url=cart["checkout_url"],
                lines=[CheckoutLine.model_validate(line) for line in cart["lines"]],
                unmatched=unmatched,
                total_text=cart["total_text"],
                note=(
                    "Pickup at this Kettle Range store. Open checkout_url and pay on "
                    "Kettle Range. This service does not take a card number. "
                    "The link is the guest session for this cart."
                ),
            )

        return await self._outpost_checkout(request, location, cart_lines, unmatched)

    async def _outpost_checkout(
        self,
        request: HandoffRequest,
        location: RetailerLocation,
        cart_lines: list[dict],
        unmatched: list[str],
    ) -> GroceryCheckout:
        """Fill an Outpost cart on the server and return one checkout link."""
        storefront = location.storefront_url
        if not storefront.endswith("/"):
            storefront += "/"
        provider = self.providers.get(request.retailer)
        start_cart = getattr(provider, "start_filled_cart", None)
        if start_cart is None:
            raise ProviderError("Outpost checkout is unavailable.")
        filled = await start_cart(location, cart_lines)
        lines = [
            CheckoutLine(
                requested_name=line["requested_name"],
                product_name=line["product_name"],
                quantity=line["quantity"],
                price_text=line["price_text"],
            )
            for line in cart_lines
        ]
        total_text = None
        if filled.get("grand_total") is not None:
            total_text = f"${float(filled['grand_total']):.2f}"
        cart_id = str(uuid4())
        await save_outpost_cart(
            cart_id,
            {
                "store_name": location.name,
                "storefront_url": storefront,
                "cart_api": f"{storefront.rstrip('/')}/api/cart",
                "lines": [line.model_dump(mode="json") for line in lines],
                "items": [
                    {
                        "item": line["store_product_id"],
                        "quantity": int(line["quantity"])
                        if float(line["quantity"]).is_integer()
                        else line["quantity"],
                        "substitutable": True,
                    }
                    for line in cart_lines
                ],
                "unmatched": unmatched,
            },
        )
        await save_outpost_session(
            cart_id,
            {"storefront_url": storefront, "cookies": filled.get("cookies") or []},
        )
        return GroceryCheckout(
            retailer=request.retailer,
            location=location,
            checkout_url=f"{public_host()}{shop_checkout_path(cart_id, storefront)}",
            lines=lines,
            unmatched=unmatched,
            total_text=total_text,
            cart_prefilled=True,
            note=(
                "Open checkout_url. The Outpost cart is already filled with these "
                "items. Pay on that page. Curbside adds its fee after a pickup time "
                "is chosen. This service does not take a card number or the Outpost "
                "password."
            ),
        )

    async def _location_for(self, retailer: RetailerId, location_id: str | None):
        provider = self.providers.get(retailer)
        if provider is None:
            raise ProviderError(f"Unsupported retailer: {retailer}")
        locations = await provider.locations()
        if not locations:
            raise ProviderError(f"No locations configured for {retailer.value}")
        location = next((candidate for candidate in locations if candidate.id == location_id), locations[0])
        if location_id and location.id != location_id:
            raise ProviderError(f"Unknown {retailer.value} location: {location_id}")
        return provider, location

    async def _best_match(self, provider: RetailerProvider, item: GroceryItem, location_id: str):
        try:
            matches = await provider.search(item, location_id=location_id, limit=5)
        except ProviderError:
            return None
        available = [
            match for match in matches if match.product_id and match.available is not False
        ]
        if not available:
            return None
        return min(
            available,
            key=lambda match: (
                match.price is None,
                match.price if match.price is not None else 0,
                -match.confidence,
            ),
        )

    async def plan_carts(
        self,
        items: list[GroceryItem],
        kettle_location_id: str | None = None,
        outpost_location_id: str | None = None,
    ) -> dict:
        """Assign each item to the store that can sell it, preferring the lower price."""
        preferred = {
            RetailerId.KETTLE_RANGE: kettle_location_id,
            RetailerId.OUTPOST: outpost_location_id,
        }
        locations = {}
        for retailer, location_id in preferred.items():
            if retailer not in self.providers:
                continue
            _provider, location = await self._location_for(retailer, location_id)
            locations[retailer] = location
        grouped: dict[RetailerId, list[dict]] = {retailer: [] for retailer in locations}
        unmatched: list[str] = []
        for item in normalize_items(items):
            choices = []
            for retailer, location in locations.items():
                match = await self._best_match(self.providers[retailer], item, location.id)
                if match is not None:
                    choices.append((retailer, match))
            if not choices:
                unmatched.append(item.name)
                continue
            retailer, match = min(
                choices,
                key=lambda pair: (
                    pair[1].price is None,
                    pair[1].price if pair[1].price is not None else 0,
                    -pair[1].confidence,
                ),
            )
            grouped[retailer].append(
                {
                    "name": item.name,
                    "quantity": item.quantity,
                    "unit": item.unit,
                    "product_name": match.name,
                    "price_text": match.price_text,
                    "product_url": match.product_url,
                    "product_id": match.product_id,
                }
            )
        carts = []
        for retailer, lines in grouped.items():
            if not lines:
                continue
            carts.append(
                {
                    "retailer": retailer.value,
                    "location": locations[retailer].model_dump(mode="json"),
                    "lines": lines,
                }
            )
        return {"carts": carts, "unmatched": unmatched}

    async def start_spanning_checkout(
        self,
        items: list[GroceryItem],
        kettle_location_id: str | None = None,
        outpost_location_id: str | None = None,
    ) -> dict:
        """Fill one cart at each store that has some of the list."""
        plan = await self.plan_carts(items, kettle_location_id, outpost_location_id)
        if not plan["carts"]:
            raise ProviderError("Nothing in stock matched this list.")
        started = []
        errors = []
        for cart in plan["carts"]:
            request = HandoffRequest(
                retailer=RetailerId(cart["retailer"]),
                location_id=cart["location"]["id"],
                items=[
                    GroceryItem(
                        name=line["name"],
                        quantity=line["quantity"],
                        unit=line.get("unit"),
                    )
                    for line in cart["lines"]
                ],
            )
            try:
                checkout = await self.start_checkout(request)
            except ProviderError as exc:
                errors.append(f"{cart['retailer']}: {exc}")
                continue
            started.append(checkout.model_dump(mode="json"))
        if not started:
            raise ProviderError(errors[0] if errors else "Nothing in stock matched this list.")
        return {"carts": started, "unmatched": plan["unmatched"], "errors": errors}

    async def get_handoff(self, handoff_id: str) -> GroceryHandoff | None:
        handoff = self._handoffs.get(handoff_id)
        if handoff is not None:
            return handoff
        payload = await load_handoff(handoff_id)
        if payload is None:
            return None
        handoff = GroceryHandoff.model_validate(payload)
        self._handoffs[handoff_id] = handoff
        return handoff

    async def create_template(self, request: TemplateRequest) -> GroceryOrderTemplate:
        provider = self.providers.get(request.retailer)
        if provider is None:
            raise ProviderError(f"Unsupported retailer: {request.retailer}")
        locations = await provider.locations()
        if request.location_id and not any(
            location.id == request.location_id for location in locations
        ):
            raise ProviderError(
                f"Unknown {request.retailer.value} location: {request.location_id}"
            )

        template = GroceryOrderTemplate(
            id=str(uuid4()),
            name=request.name,
            retailer=request.retailer,
            items=normalize_items(request.items),
            location_id=request.location_id,
            postal_code=request.postal_code,
        )
        self._templates[template.id] = template
        await save_template(template.id, template.model_dump(mode="json"))
        return template

    async def get_template(self, template_id: str) -> GroceryOrderTemplate | None:
        template = self._templates.get(template_id)
        if template is not None:
            return template
        payload = await load_template(template_id)
        if payload is None:
            return None
        template = GroceryOrderTemplate.model_validate(payload)
        self._templates[template_id] = template
        return template

    async def list_templates(self) -> list[GroceryOrderTemplate]:
        persisted = [
            GroceryOrderTemplate.model_validate(payload)
            for payload in await load_templates()
        ]
        combined = {template.id: template for template in persisted}
        combined.update(self._templates)
        return sorted(combined.values(), key=lambda template: template.created_at, reverse=True)

    async def create_handoff_from_template(
        self,
        template_id: str,
    ) -> GroceryHandoff | None:
        template = await self.get_template(template_id)
        if template is None:
            return None
        return await self.create_handoff(template.handoff_request())

    async def create_schedule(self, request: ScheduleRequest) -> GrocerySchedule:
        template = await self.get_template(request.template_id)
        if template is None:
            raise ProviderError("template not found")
        try:
            upcoming = next_occurrence(request.weekday, request.time, request.timezone)
        except ValueError as exc:
            raise ProviderError(str(exc)) from exc
        schedule = GrocerySchedule(
            id=str(uuid4()),
            template_id=template.id,
            name=request.name,
            weekday=request.weekday.strip().lower(),
            time=request.time.strip(),
            timezone=request.timezone.strip(),
            next_run_at=upcoming,
        )
        self._schedules[schedule.id] = schedule
        await save_schedule(schedule.id, schedule.model_dump(mode="json"))
        return schedule

    async def list_schedules(self) -> list[GrocerySchedule]:
        persisted = [
            GrocerySchedule.model_validate(payload) for payload in await load_schedules()
        ]
        combined = {schedule.id: schedule for schedule in persisted}
        combined.update(self._schedules)
        return sorted(combined.values(), key=lambda schedule: schedule.created_at, reverse=True)

    async def cancel_schedule(self, schedule_id: str) -> GrocerySchedule | None:
        schedule = next(
            (item for item in await self.list_schedules() if item.id == schedule_id),
            None,
        )
        if schedule is None:
            return None
        cancelled = schedule.model_copy(update={"enabled": False})
        self._schedules[cancelled.id] = cancelled
        await save_schedule(cancelled.id, cancelled.model_dump(mode="json"))
        return cancelled

    async def run_due_schedules(self, now: datetime | None = None) -> list[GrocerySchedule]:
        """Refresh product links for schedules whose time has arrived.

        A run does not fill a cart or take payment. The shopper still opens the handoff.
        """
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        finished: list[GrocerySchedule] = []
        for schedule in await self.list_schedules():
            if not schedule.enabled or schedule.next_run_at > current:
                continue
            try:
                handoff = await self.create_handoff_from_template(schedule.template_id)
            except ProviderError as exc:
                updated = schedule.model_copy(
                    update={
                        "last_run_at": current,
                        "last_error": str(exc),
                        "next_run_at": current + timedelta(hours=1),
                    }
                )
            else:
                if handoff is None:
                    updated = schedule.model_copy(
                        update={
                            "last_run_at": current,
                            "last_error": "template not found",
                            "next_run_at": current + timedelta(hours=1),
                        }
                    )
                else:
                    updated = schedule.model_copy(
                        update={
                            "last_run_at": current,
                            "last_handoff_id": handoff.id,
                            "last_error": None,
                            "next_run_at": following_week(schedule.next_run_at),
                        }
                    )
                    while updated.next_run_at <= current:
                        updated = updated.model_copy(
                            update={"next_run_at": following_week(updated.next_run_at)}
                        )
            self._schedules[updated.id] = updated
            await save_schedule(updated.id, updated.model_dump(mode="json"))
            finished.append(updated)
        return finished


service = ShoppingListService()
