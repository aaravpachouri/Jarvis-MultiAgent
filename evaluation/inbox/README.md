# Inbox for new labelled prompts

Drop a text file here named `something.txt` with one line per prompt:

    agent.id|the prompt text      (agent ids as in agents/*/manifest.json)
    none|hello there              (small talk or anything that should stay unrouted)

The nightly self-learning job scores each new file ONCE as held-out data (the
model has never seen it), freezes that first score, and from then on may train
on it. Real prompts the system got wrong are worth far more than synthetic ones.
