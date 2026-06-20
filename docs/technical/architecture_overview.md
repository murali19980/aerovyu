# 🏛️ AeroVyu Architecture Overview

AeroVyu is designed as a sovereign, local-first multi-agent cognitive system. It emphasizes security, low latency, and operational resilience by coordinating multiple concurrent agents in isolated contexts.

---

## 🗺️ High-Level System Flow

The following text flow diagram outlines the message dispatch and security loop:

```text
  [ Telegram Bot ] <=========> [ TelegramAgent ] 
                                     ||
                                     ||  (1. Request Token)
                                     \/
                             [ AuthGateway / TA ]  <--- (Checks Role & Capabilities)
                                     ||
                                     ||  (2. Returns Signed JWT)
                                     \/
  [ Web Scraper ]  <=========> [ MessageBus ] ==========> [ Specialist Agents ]
                                     ||                         ||
                                     || (3. Write log / wiki)   || (Execute Task)
                                     \/                         \/
                              [ DatabaseAgent ] <======== [ SkillsAgent ] (Bias selection)
```

---

## 🧩 Core Architectural Components

### 1. The Asynchronous MessageBus (`MessageBus`)
The backbone of AeroVyu communication is a thread-safe, coroutine-based `MessageBus`.
* **Registration**: When an agent boots, it registers its identifier and its *capabilities* (e.g. `data.translate`, `compliance.ip_audit`).
* **Ephemeral Mailbox Queues**: Registration spawns an isolated `asyncio.Queue` (default size 100) dedicated to that agent.
* **Capability Discovery**: Agents dynamically query the bus to discover active agent IDs that possess a given capability, enabling decoupled and hot-swappable agents.

### 2. Cryptographic Token Gateways (`TokenAuthority` & `AuthGateway`)
Inter-agent messages are gated by signed JSON Web Tokens (JWTs).
* **TokenAuthority**: Loaded with an asymmetric RSA keypair, it mints and signs JWTs carrying short lifespans (default 30-300s) and a list of authorized capability claims.
* **Identity-Bound Protection**: Each token embeds a unique `jti` claim and the specific calling `agent_id`. In `BaseAgent.run()`, the bus intercepts the message and verifies that the `sender` matches the token's `agent_id` claim, preventing forwarding/privilege-escalation attacks.
* **Receiver Verification**: Verifies that the recipient agent matches the capability profile permitted in the JWT claims before executing the process loop.

### 3. Self-Healing Wiki Index Stack (`wiki_helper.py`)
Agents log operational events, errors, and outcomes into structured local markdown wikis.
* **Versioned Locking**: Concurrent writes to a wiki are synchronized using versioned lockfiles (`.lock`). If a lock is held, the agent automatically writes to a temporary `provisional.md` file.
* **Reconciliation Loop**: When a circuit breaker recovers and transitions back to `CLOSED`, the agent executes reconciliation. Non-conflicting provisional writes are merged into the main `wiki.md`, while duplicate or conflicting records are quarantined into `quarantine.md`.

### 4. Circuit Breakers (`CircuitBreaker`)
To prevent cascading system load (especially when querying external resources or heavy offline LLMs), every agent inherits a circuit-breaker monitor:
* **States**: `CLOSED` (operational), `OPEN` (cooling down / offline), and `HALF-OPEN` (testing recovery).
* **Failure Gates**: Reaches a fail threshold (e.g. 5 consecutive errors) -> opens breaker, raising an exception immediately to prevent loop blockages.
* **Notifications**: Opening or closing the breaker publishes structured bus events that Telegram logs directly to whitelisted administrators.

### 5. Asynchronous LLM Proxy (`OllamaProxy`)
LLM queries are funneled through a shared `OllamaWorker` wrapped in an `OllamaProxy`:
* **Auditing**: Records structured audit events (`logs/ollama_audit.jsonl`) carrying request prompts (100-character safe preview) and response outcomes (length, mock status, failure flags).
* **Model Routing**: Integrates `ModelRouter` to automatically map tasks to target local models (e.g., `phi3:mini`, `phi4-mini:latest`, `Granite Vision`).
