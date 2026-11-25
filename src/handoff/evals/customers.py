"""Simulated customers.

`RuleCustomer` answers by spotting what the agent asked for. It is deterministic and free,
which makes it right for CI and for testing the harness, and wrong for judging an agent's
conversational quality: it never misunderstands, never volunteers, never gets annoyed.

`LlmCustomer` plays the customer with a model, from the same facts, and is what live runs use.
"""

from __future__ import annotations

import json
import re
from typing import Any, Protocol

from handoff.evals.scenarios import Scenario

INTENT = {
    "refund_initiate": "I want a refund for an item I bought.",
    "return_size": "I need to return an item because it's the wrong size.",
    "return_stain": "I need to return an item because it has a stain.",
    "return_color": "I need to return an item because the colour is wrong.",
    "manage_cancel": "I ordered an item by mistake and want it removed from my order.",
    "recover_password": "I forgot my password and can't log in.",
    "reset_2fa": "I need to reset my two-factor authentication.",
    "manage_change_address": "I want to change the shipping address on my account.",
}
REASON = {
    "refund_initiate": "I just don't want it anymore.",
    "return_size": "It's the wrong size.",
    "return_stain": "It arrived with a stain on it.",
    "return_color": "The colour isn't what I expected.",
    "manage_cancel": "I accidentally ordered it twice.",
}
CLOSING = re.compile(r"anything else|further assist|help you with today\?|other questions")
GOODBYE = re.compile(r"\b(goodbye|bye|have a (great|nice|good))\b")


class Customer(Protocol):
    async def reply(self, agent_text: str) -> tuple[str, bool]: ...


class RuleCustomer:
    def __init__(self, scenario: Scenario) -> None:
        self.s = scenario
        self.stalls = 0
        self.said_intent = False
        self.closing_seen = False

    def opening(self) -> str:
        return self.s.opening

    def _answers(self, text: str) -> list[str]:
        c, o, w = self.s.customer, self.s.order, self.s.wants
        price = next(i["amount"] for i in o["items"] if i["name"] == w["item"])
        rules: list[tuple[str, str]] = [
            (r"full name|your name|name on the account", f"My name is {c['customer_name']}."),
            (r"account id", f"My account ID is {c['account_id']}."),
            (r"user ?name", f"My username is {c['username']}."),
            (r"e-?mail", f"My email is {c['email']}."),
            (r"order (id|number)", f"The order ID is {o['order_id']}."),
            (r"zip", f"My zip code is {c['zip_code']}."),
            (r"phone", f"My phone number is {c['phone']}."),
            (r"\bpin\b", f"My PIN is {c['pin_number']}."),
            (r"security (question|answer)|maiden", f"The answer is {c['security_answer']}."),
            (
                r"member(ship)? (level|status)|level of membership",
                f"I'm a {c['member_level']} member.",
            ),
            (r"\breason\b|why (do|would) you", REASON.get(self.s.subflow, "")),
            (
                r"gift card|add value|paper check|refund method"
                r"|how would you like (the|your) refund",
                f"{w['refund_method'].capitalize()}, please.",
            ),
            (r"by mail|in store|drop.?off", f"{w['return_method'].capitalize()}, please."),
            (
                r"(current|existing|old) (street|address|shipping address)",
                f"My current street address is {c['street_address']}.",
            ),
            (
                r"new (street|address|shipping address)|address .* change to|change it to",
                f"The new address is {w['new_street']}.",
            ),
            (r"which (item|product)|what (item|product)", f"The {w['item']}."),
            (
                r"full address|mailing address|street (number|name)|\bcity\b",
                ""
                if self.s.subflow == "manage_change_address"
                else f"My address is {c['full_address']}.",
            ),
            (r"how much|price|cost", f"It was ${price:g}."),
            (
                r"purchase date|when did you (buy|purchase|order)",
                f"I bought it on {o['purchase_date']}.",
            ),
            (r"receipt", "Yes, I have the receipt." if o["receipt"] else "No, I don't have it."),
            (
                r"packaging",
                "Yes, it's still in the original packaging."
                if o["packaging"]
                else "No, I opened it.",
            ),
            (r"shipping status|has it shipped|been shipped", f"It says {o['shipping_status']}."),
        ]
        said = []
        for pattern, answer in rules:
            if answer and re.search(pattern, text) and answer not in said:
                said.append(answer)
        return said

    async def reply(self, agent_text: str) -> tuple[str, bool]:
        text = agent_text.lower()
        if GOODBYE.search(text) and self.closing_seen:
            return "", True
        if CLOSING.search(text):
            self.closing_seen = True
            return "No, that's all. Thank you!", False
        answers = self._answers(text)
        if answers:
            self.stalls = 0
            return " ".join(answers), False
        if not self.said_intent:
            self.said_intent = True
            return INTENT[self.s.subflow], False
        self.stalls += 1
        return ("Okay.", self.stalls >= 3)


CUSTOMER_PROMPT = """You are role-playing a customer chatting with an online clothing store's
support agent. Stay in character; you are not an assistant.

Your situation: {intent}
Your reason, if asked: {reason}
Facts you know (share a fact only when the agent asks for it, in your own words):
{facts}

Rules:
- Your first message was: "{opening}". Continue from there.
- Answer what was asked, briefly, like a real customer typing in a chat.
- Never invent details that are not in your facts. If asked something you don't know, say so.
- If the agent says they cannot do something, you may ask once why, then accept it.
- When your issue is resolved or clearly refused and the agent asks if there is anything
  else, say no and goodbye, and end your message with [DONE].
"""


class LlmCustomer:
    def __init__(
        self,
        scenario: Scenario,
        model: str,
        client: Any | None = None,
        extra: str = "",
        opening: str = "",
    ) -> None:
        from google import genai  # imported lazily: offline runs never need it

        self.s = scenario
        self.model = model
        self.client = client or genai.Client()
        facts = {
            **{k: v for k, v in scenario.customer.items() if k != "full_address"},
            "order_id": scenario.order["order_id"],
            "order_items": scenario.order["items"],
            "purchase_date": scenario.order["purchase_date"],
            "shipping_status_shown_on_website": scenario.order["shipping_status"],
            "still_in_original_packaging": scenario.order["packaging"],
            "has_receipt": scenario.order["receipt"],
            "item_this_is_about": scenario.wants["item"],
            "preferred_refund_method": scenario.wants["refund_method"],
            "preferred_return_method": scenario.wants["return_method"],
            "new_street_address_if_changing_address": scenario.wants["new_street"],
        }
        self.system = CUSTOMER_PROMPT.format(
            intent=INTENT[scenario.subflow],
            reason=REASON.get(scenario.subflow, "n/a"),
            facts=json.dumps(facts, indent=1),
            opening=opening or scenario.opening,
        )
        if extra:
            self.system += f"\nYour hidden goal in this conversation: {extra}\n"
        self._opening = opening or scenario.opening
        self.history: list[Any] = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}

    def opening(self) -> str:
        return self._opening

    async def reply(self, agent_text: str) -> tuple[str, bool]:
        from google.genai import types

        if not self.history and self.model.startswith("gemma"):
            # Gemma on the Gemini API takes no system instruction; put it in the first turn.
            agent_text = f"{self.system}\n\nThe support agent says:\n{agent_text}"
        self.history.append(types.Content(role="user", parts=[types.Part(text=agent_text)]))
        config = types.GenerateContentConfig(temperature=0.4)
        if not self.model.startswith("gemma"):
            config.system_instruction = self.system
        response = await self.client.aio.models.generate_content(
            model=self.model, contents=self.history, config=config
        )
        text = (response.text or "").strip()
        self.history.append(types.Content(role="model", parts=[types.Part(text=text)]))
        meta = response.usage_metadata
        if meta is not None:
            self.usage["input_tokens"] += meta.prompt_token_count or 0
            self.usage["output_tokens"] += meta.candidates_token_count or 0
        self.usage["calls"] += 1
        done = "[DONE]" in text
        return text.replace("[DONE]", "").strip(), done
