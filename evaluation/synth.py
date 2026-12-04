"""Seeded synthetic prompt generator (labelled SYNTHETIC, never counted as evidence of real-world accuracy).

Used as extra training signal and as a fresh nightly regression set. Each
agent gets verb and object pools; frames are mixed so the model cannot just
memorise one phrasing.
"""
from __future__ import annotations

import random

POOLS = {
    "planning.planner": {
        "frames": ["{v} {o}", "Can you {v} {o}", "I need to {v} {o}", "Help me {v} {o}", "{v} {o} before {t}", "What is the best way to {v} {o}"],
        "v": ["plan", "schedule", "organise", "map out", "lay out", "sequence", "prioritise", "structure", "split up", "break down"],
        "o": ["my exam revision", "my week", "my homework", "my project tasks", "my study time", "my chapters", "my fitness routine", "my college applications", "my coding practice", "my reading list", "my science fair work", "the next two weeks"],
        "t": ["Friday", "the finals", "next month", "March", "the deadline"],
    },
    "research.athena": {
        "frames": ["{v} {o}", "Can you {v} {o}", "I want to know {v} {o}", "Help me understand {v} {o}", "What does the evidence say about {o}"],
        "v": ["explain", "analyse", "investigate", "compare", "summarise", "evaluate", "discuss", "explore"],
        "o": ["how vaccines work", "the causes of inflation", "the effects of social media on teenagers", "solar versus wind power", "how memory works", "the benefits of meditation", "why the Roman empire fell", "how GPS works", "the risks of fast fashion", "whether coffee is healthy", "how the immune system works", "tides and the moon"],
        "t": [""],
    },
    "search.scout": {
        "frames": ["{v} {o}", "Can you {v} {o}", "Please {v} {o}", "I need you to {v} {o}"],
        "v": ["find", "look up", "search for", "locate", "get me", "check online for", "google"],
        "o": ["the cheapest flight to Mumbai", "today's weather in Pune", "the nearest hospital", "the latest cricket scores", "a good biryani place nearby", "the official JEE website", "reviews of the Pixel phone", "the opening hours of the national museum", "the price of a Kindle", "the newest Python release", "bus timings to the airport", "the capital of Australia"],
        "t": [""],
    },
    "documentation.scribe": {
        "frames": ["{v} {o}", "Can you {v} {o}", "Please {v} {o}", "I need you to {v} {o}"],
        "v": ["write", "draft", "compose", "rewrite", "proofread", "polish", "put together", "edit"],
        "o": ["an email to my principal", "a cover letter", "a thank you message", "a short report on my lab", "a README for my project", "release notes for the update", "meeting minutes from today", "a formal complaint letter", "an apology message", "a recommendation letter request", "the user manual", "a summary of these notes"],
        "t": [""],
    },
    "memory.notes": {
        "frames": ["{v} {o}", "Please {v} {o}", "Can you {v} {o}", "{v} that {o}"],
        "v": ["remember", "note down", "save", "write down", "jot down", "keep in mind", "store", "don't forget", "remind me", "add a note"],
        "o": ["my exam is on Monday", "the meeting is at 4pm", "the password hint is my pet's name", "I owe Sam ten rupees", "the shop closes at nine", "to buy milk tomorrow", "my cousin's birthday is in May", "the form is due Thursday", "the wifi is in the drawer", "the dentist called"],
        "t": [""],
    },
    "coding.forge": {
        "frames": ["{v} {o}", "Can you {v} {o}", "Please {v} {o}", "I need to {v} {o}"],
        "v": ["write", "debug", "fix", "refactor", "implement", "review", "test", "optimise", "build"],
        "o": ["a Python script that sorts a list", "the bug in my React component", "a function that checks palindromes", "my Java class", "a web scraper in Python", "the failing unit tests", "a calculator app", "my sorting algorithm", "the error in my SQL query", "a command line tool in Go", "my Flask routes", "the memory leak in my C program"],
        "t": [""],
    },
    "systems.atlas": {
        "frames": ["{v} {o}", "Can you {v} {o}", "How do I {v} {o}", "Help me {v} {o}"],
        "v": ["integrate", "connect", "design the integration for", "wire up", "sync", "architect"],
        "o": ["Stripe with my store", "Slack with my forms", "my app with the Twilio API", "two microservices over webhooks", "my database with a CRM", "Google Calendar with Notion", "a payment gateway into my site", "an OAuth login flow", "an API gateway for my services", "Zapier with my spreadsheet"],
        "t": [""],
    },
    "deployment.launch": {
        "frames": ["{v} {o}", "Can you {v} {o}", "How do I {v} {o}", "Help me {v} {o}"],
        "v": ["deploy", "host", "publish", "ship", "launch", "check readiness of", "put live", "release"],
        "o": ["my website on Vercel", "my Flask app on Render", "my portfolio site", "my API to production", "my app with a custom domain", "my React build to the cloud", "the new version without downtime", "my Docker container", "my bot to a server", "my project from localhost"],
        "t": [""],
    },
    "trading.quant": {
        "frames": ["{v} {o}", "Can you {v} {o}", "Show me {o}", "What about {o}"],
        "v": ["analyse", "backtest", "check", "track", "compare"],
        "o": ["the Nifty trend today", "Infosys share price", "a momentum strategy", "Bitcoin and Ethereum prices", "the top gainers on NSE", "Tesla stock performance", "the forex market this week", "my stock portfolio risk", "the daily market brief"],
        "t": [""],
    },
    "none": {
        "frames": ["{o}"],
        "v": [""],
        "o": ["hello", "hi there", "hey", "how are you", "how's it going", "thanks", "thank you so much", "good morning", "good evening", "good night", "bye", "see you later", "ok", "okay cool", "sounds good", "nice", "lol", "haha that's funny", "wow", "hmm", "I'm bored", "I'm tired", "I'm happy today", "you're great", "who are you", "what's your name", "what can you do", "tell me a joke", "tell me something fun", "never mind", "just chatting", "yo", "sup", "fine thanks", "not much", "cool", "alright", "I see", "interesting", "really", "oh no", "yes", "no", "maybe", "sure", "help"],
        "t": [""],
    },
}


def generate(seed: int, per_agent: int = 40) -> list[tuple[str, str]]:
    rng = random.Random(seed)
    rows: list[tuple[str, str]] = []
    for label, pool in POOLS.items():
        seen = set()
        attempts = 0
        while len(seen) < per_agent and attempts < per_agent * 20:
            attempts += 1
            frame = rng.choice(pool["frames"])
            text = frame.format(v=rng.choice(pool["v"]), o=rng.choice(pool["o"]), t=rng.choice(pool["t"]))
            text = " ".join(text.split())
            if text and text not in seen:
                seen.add(text)
                if rng.random() < 0.3:
                    text = text.lower()
                rows.append((label, text))
    rng.shuffle(rows)
    return rows
