Web browser plugin to inject/scrape from claude.ai, chatgpt.com, etc.

Right now, this extension works well; however, I have higher goals.


RIght now, when you chat with an AI model in your browser, it can interact with the MCP, but it won't always pay attention.

You should make a browser extension (firefox and Chromium) that 

---

Claude Code plugin

---

VS Code extension

---

After a consolidation run, the AI should be able to ask questions. On the Questions page, there should be a button to generate new questions.

When this is pressed, the AI will dismiss existing pending questions and create new questions. To do this, you will give the AI a collection of related tags and prompt the AI to come up with some sort of question about it.

It should be a button with the little arrow built in. If they press the button, it'll choose at random. If they choose the dropdown arrow, they can say "Ask me questions about...". At this point, they will give a prompt, and the AI will 1) ingest this, but also 2) generate a few questions based off of this and the user's tags to try to get further insight, whether that be factual questions, emotional, or whatever the human seems to be getting at.

Sort questions by priority

THe answer button should not be a checkmark. Right now, it looks like a yes/no answer to the question, not an "I want to answer" vs dismiss.

When asking questions, the bot should have an option in settings to ask personality-based questions (or something similar). If this is enabled, the bot should sprinkle in one or two questions like "what are your goals in life" or something else it doesn't know. This should be disabled by default.

Whenever it asks questions, the bot can first do a further query based on what it sees and ask for more facts to form the question, or to see if the question is already answered.

The questions tag should default to the pending page, not all.

When a question is auto answered, the bot should generate an answer to the question and store it.

When the user answers questions, it should be ingested as:

1. System asks question
2. User answers

Similar to a normal conversation, but in reverse

Questions should check if the question has already been asked and/or answered before it's saved. If the question has been asked, don't save it.

---

In the consolidation run, the ai should check for duplicate facts. If duplicate facts exist, they should be merged.

---

To speed up processing, queries should be parallelized wherever it's relevant. Feel free to split one background job into further jobs if relevant.

The whole bot framework should be async when dealing with the AI model.

---

There should be a tasks pane, like in jellyfin. From here, you can see any automated tasks, when they last ran, when they're next scheduled, how often they run, and so on. This is for routine tasks like 

---

I want to split out "Facts" and "Sources".

The model should store both an extracted fact and the source text (whatever relevant context).

The extracted fact must be atomic. The source should be quoted.

---

Certainty vs importance scales?

Beyond the three dimensions you've identified, facts can be classified by their **nature, origin, and utility**. Here are several additional ways to categorize them:

---

When extracting json from the LLM, don't assume they gave good data. I want to support having the LLM reason a bit first. So find the JSON at the end or in the middle or beginning or wherever in the string it is.

You should tell the AI to delineate the JSON with ```s (including with a json header)

---

Session facts should be scoped to the session. So pinning a session fact should pin it, but only to the session.

---

Something something platform

---

### 1. Temporal Stability
Facts aren't always permanent. Classifying them by "shelf-life" helps determine how often they need to be re-verified.
* **Immutable Facts:** Constants that do not change (e.g., the atomic weight of Gold, historical dates).
* **Transient Facts:** Data points that are true now but have an expiration date (e.g., "The current President is X," or "The temperature is 22°C").
* **Stochastic Facts:** Facts based on probability or trends rather than certainties (e.g., "Smoking increases the risk of lung cancer").

### 2. Method of Verification
How we know a fact is true changes how we use it in an argument or database.
* **Empirical Facts:** Verified through direct observation or experimentation (e.g., "Water boils at 100°C at sea level").
* **Analytical (Logical) Facts:** True by definition or mathematical proof (e.g., $2 + 2 = 4$).
* **Anecdotal Facts:** True for a specific instance but not necessarily generalizable (e.g., "My car started this morning").

### 3. Contextual Scope
This classifies how widely the fact applies.
* **Universal:** True across all known contexts (e.g., laws of physics).
* **Local/Specific:** True only within a specific system, jurisdiction, or framework (e.g., "In the UK, people drive on the left").
* **Conditional:** True only if certain prerequisites are met (e.g., "If $x$ is a prime number greater than 2, then $x$ is odd").

### 4. Functional Relationship
This looks at how the fact interacts with other pieces of information.
* **Foundational Facts:** Core truths upon which an entire theory or system is built.
* **Derivative Facts:** Facts that are inferred or calculated from foundational facts.
* **Correlative vs. Causal:** Distinguishing whether a fact describes a relationship ($A$ happens with $B$) or a mechanism ($A$ causes $B$).

### 5. Accessibility and Transparency
This is crucial for data science and journalism.
* **Public vs. Proprietary:** Is the fact common knowledge, or is it hidden behind a paywall/classification?
* **Traceable vs. Dark:** Can the fact be traced back to a primary source, or is it "floating" (e.g., "Studies show..." without a citation)?

---

### Summary Table: Fact Classification Framework

| Category | Scale / Types |
| :--- | :--- |
| **Persistence** | Immutable ↔ Transient |
| **Origin** | Empirical ↔ Analytical ↔ Anecdotal |
| **Scope** | Universal ↔ Local |
| **Complexity** | Atomic (simple) ↔ Compound (complex) |
| **Accessibility** | Open ↔ Restricted |

Would you like me to develop a specific taxonomy or a scoring system for one of these categories?
