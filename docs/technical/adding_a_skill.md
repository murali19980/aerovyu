# 🧠 Developer Guide: Adding a New Skill

AeroVyu implements a modular skill loading system through the **SkillsAgent**. Skills are represented as structured Markdown (`.md`) files loaded dynamically at runtime. This guide describes how to write and register a new skill.

---

## 📁 Step 1: Create the Skill File
Create a new Markdown file inside the appropriate category directory in the skills folder (e.g. `skills/utility/custom_scraper.md`):

```markdown
# Custom Scraper Skill
This skill enables advanced HTML DOM parsing for javascript-rendered pages.

## Category
utility

## Preferred Model
phi3:mini

## Description
Extracts CSS elements and structures DOM trees from dynamic web platforms.

## System Prompt Addition
When scraping custom JS sites, focus heavily on parsing `<script>` and `window.__INITIAL_STATE__` JSON dumps. Format key data arrays in clean CSV lists.

## Conflicts With
simple_scraper, basic_cleaner

## Requires Capability
data.scrape
```

---

## 🔍 Step 2: Validate Required Sections
The `SkillsAgent` parses skills files using strict regular expression mappings. You **MUST** include all 6 header sections inside your skill file exactly as shown:

1. **Category**: Classification grouping (e.g., `utility`, `finance`, `nlp`).
2. **Preferred Model**: The target local LLM (e.g., `phi3:mini`, `phi4-mini:latest`).
3. **Description**: Concise one-sentence overview explaining the skill's utility.
4. **System Prompt Addition**: The custom system instruction injected into the agent when this skill is enriched.
5. **Conflicts With**: Comma-separated list of conflicting skill names to prevent compatibility issues (or `none` if none).
6. **Requires Capability**: The specific security capability claim needed to run this skill (e.g. `data.scrape`).

---

## 🔌 Step 3: Verify and Load
When the `SkillsAgent` boots, it automatically walks the skills folder (`AEROVYU_SKILLS_DIR` env variable) and loads all valid `.md` profiles.

1. **List Active Skills**: Check if your new skill appears in the active classification catalog:
   * Dispatch a message to the SkillsAgent carrying the `list` action:
     ```json
     {
       "action": "list"
     }
     ```
2. **Test Semantic Detection**: Check if the agent semantic parser correctly identifies and assigns your custom skill:
   * Dispatch a message carrying the `detect` action with a prompt query:
     ```json
     {
       "action": "detect",
       "user_message": "Scrape stock trends from dynamic JS finance pages"
     }
     ```
   * Confirm the SkillsAgent responds with your loaded custom skill!
