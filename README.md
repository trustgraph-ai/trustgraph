<div align="center">

<img src="TG-fullname-logo.svg" width=100% />

[![Docker Pulls](https://github.com/trustgraph-ai/badges/blob/master/docker-pulls.svg)](https://hub.docker.com/u/trustgraph) [![PyPI version](https://img.shields.io/pypi/v/trustgraph.svg)](https://pypi.org/project/trustgraph/) ![License](https://img.shields.io/badge/license-Apache%202.0-blue) ![E2E Tests](https://github.com/trustgraph-ai/trustgraph/actions/workflows/release.yaml/badge.svg)
[![Discord](https://img.shields.io/discord/1251652173201149994
)](https://discord.gg/kT5dAsaj8v)

[**Website**](https://trustgraph.ai) | [**YouTube**](https://www.youtube.com/@TrustGraphAI?sub_confirmation=1) | [**Playground**](https://docs.google.com/forms/d/e/1FAIpQLSeTnF22ZjUP20FWV--VvS5606x-5cOvnKty6AqcPdtlnPuqbQ/viewform) | [**Self-Host**](https://config-ui.demo.trustgraph.ai/) | [**Docs**](https://docs.trustgraph.ai) | [**Discord**](https://discord.gg/sQMwkRz5GX)

<a href="https://trendshift.io/repositories/17291" target="_blank"><img src="https://trendshift.io/api/badge/repositories/17291" alt="trustgraph-ai%2Ftrustgraph | Trendshift" style="width: 250px; height: 55px;" width="250" height="55"/></a>

</div>

---

**LLMs are probabilistic. Your AI infrastructure shouldn't be.**

Shipping reliable AI workflows takes more than an ontology and an agent framework. Even if you do have an ontology, you have to stitch together ten disconnected tools for ingestion, vectors, prompts, agents, and UI which multiplies the drift blast radius from ground truth on every single agent turn.

**[TrustGraph](https://trustgraph.ai) replaces that entire fragmented stack with a single, comprehensive AI infrastructure platform built to put your ontology into action using open W3C standards.** Your ontology defines the concepts, rules, and relationships of your business, and TrustGraph wires it directly into every layer of your AI stack. From raw document ingestion and live remote data connections, to hybrid retrieval, agent orchestration, security policies, APIs, and React UI components, TrustGraph deploys every service you need. No building required.

Deploy it on any cloud, on-prem, or locally with any LLM.

## The Full Stack, From Data to App

```text
    ┌─────────────────────────────────────────────────────────────────────────┐
    │  4. APP & UI LAYER                                                      │
    │     React UI Kit (@trustgraph/trustkit) · Portal · REST · WebSocket     │
    │     Python & TS SDKs · MCP Server · SPARQL · CLI · IAM & Multi-Tenant   │
    └───────────────────────────────────▲─────────────────────────────────────┘
                                        │
    ┌───────────────────────────────────┴─────────────────────────────────────┐
    │  3. INTELLIGENCE & GOVERNANCE LAYER                                     │
    │     Agent Orchestrator (ReAct · Plan-Execute · Supervisor)              │
    │     Fine-Grained Policy Engine (Allowed · Filtered · Violation)         │
    │     Fast Local Decisioning (Laya ~35ms · Cloze Classification)          │
    │     End-to-End Audit Trails & Answer Explainability                     │
    └───────────────────────────────────▲─────────────────────────────────────┘
                                        │
    ┌───────────────────────────────────┴─────────────────────────────────────┐
    │  2. ONTOLOGY, KNOWLEDGE & CONTEXT LAYER                                 │
    │     Owned Ontologies (Versioned Domain Rules, Entities & Constraints)   │
    │     OntologyRAG · Schema-Free GraphRAG · Hybrid BM25+Vector DocumentRAG │
    │     Versioned Logic, Flows, Prompts & Configs · Portable Context Cores  │
    └───────────────────────────────────▲─────────────────────────────────────┘
                                        │
    ┌───────────────────────────────────┴─────────────────────────────────────┐
    │  1. DATA & INGESTION LAYER                                              │
    │     Docling (PDF, DOCX, XLSX, PPTX, HTML, MD, CSV) · Images             │
    │     Structured Data · Policy-Governed Remote Data · Pulsar / RabbitMQ   │
    └─────────────────────────────────────────────────────────────────────────┘
```

[Additional Technical Diagrams](/diagrams)

## Why TrustGraph Beats a Patchwork AI Stack

Most AI agent stacks fail in production for two reasons:

1. **They lack a shared understanding of your business - ontology.**
2. **Context is scattered everywhere.**

Your documents live in a vector database, your prompts live in code, your business rules live in a workflow tool, and your permissions live in an API gateway. When an AI gives a wrong answer or leaks sensitive data, you have no easy way to prevent it or trace why.

TrustGraph solves this by putting **your ontology and your entire AI system in one unified, versioned platform**:

* **An ontology you actually own:** Define your domain's entities, relationships, and rules in open standards, not a vendor's proprietary format. TrustGraph uses your ontology to guide data extraction, reject facts that break your rules, and keep agents grounded in how your business actually works.
* **One source of truth for your entire AI stack:** Your ontologies, extracted facts, business logic, workflows, prompts, configurations, security policies, and audit trails all live in the same engine. No more syncing five different databases.
* **Built-in versioning without breaking live apps:** Safely version your ontologies, prompts, workflows, and data snapshots side by side, so you can test and roll out changes without duplicating infrastructure.
* **Complete, instant explainability:** Every answer your app produces is automatically linked back to the exact source document, page, ontology rule, prompt version, workflow, and security policy that generated it.
* **Security enforced on every piece of data:** Instead of coarse, all-or-nothing permissions, TrustGraph evaluates access policies on every individual fact and remote data lookup before it ever reaches an LLM or user.

| Layer / Requirement | TrustGraph | Typical Fragmented AI Stack |
| :--- | :--- | :--- |
| **Architecture** | **Single end-to-end infrastructure** from ingestion to React UI | 6–10 disconnected tools glued together with custom code |
| **Ontologies & Domain Rules** | **Open, portable ontologies you own** that guide extraction and validate facts | Proprietary vendor ontologies or no domain validation at all |
| **How AI Understands Data** | **Connected knowledge + vector search** so AI reasons over relationships, not just isolated text chunks | Vector-only search that misses connections and context |
| **System State** | Ontologies, knowledge, business logic, workflows, prompts, configs, and policies in **one store** | Scattered across databases, workflow engines, config files, and prompt registries |
| **Versioning** | **Built-in isolated versions** across ontologies, data, prompts, and logic with full traceability | Manual snapshots and fragile external version control |
| **Access Control** | **Data-level policies** evaluated on every query and remote lookup | Coarse permissions bolted on at the API gateway |
| **Audit & Explainability** | **Queryable lineage** tracing every answer to source chunks, ontologies, prompts, flows, and policies | Static text logs disconnected from data and logic |
| **App & UI Delivery** | Built-in **REST, WebSocket, MCP, SPARQL, SDKs, and React UI libraries** | Custom backend wrappers and bespoke frontend state management |
| **Models & Deployment** | Any LLM API or self-hosted open-weight model; Docker, Podman, Kubernetes, any cloud or on-prem | Vendor lock-in to one cloud or model estate |
| **License** | **Apache 2.0** | Commercial / proprietary |

---

## Capabilities Across the Stack

### 1. Data & Ingestion Layer
* **Universal Document Decoding:** Ingest PDF, DOCX, XLSX, PPTX, HTML, Markdown, CSV, images, and structured data out of the box via Docling.
* **Policy-Governed Remote Data:** Connect external data sources and query them under the same ontology, security, and audit rules as local documents.
* **Event-Driven Backbone:** Built on Apache Pulsar or RabbitMQ (Kafka experimental) with S3-compatible object storage for scalable, asynchronous pipelines.

### 2. Ontology, Knowledge & Context Layer
* **Accuracy-First Retrieval (3 Modes Built In):**
  * **OntologyRAG:** Use your versioned ontologies to guide extraction—automatically selecting the relevant ontology rules for each document chunk and rejecting any extracted facts that violate your domain constraints.
  * **Zero-Setup GraphRAG:** Automatically extract entities and relationships without defining an ontology upfront.
  * **Hybrid DocumentRAG:** Combine keyword (BM25) and vector search with cross-encoder reranking—and filter vector results by entity type.
* **Steerable Retrieval:** Control exactly what context the AI pulls by filtering on entity types, relationships, languages, or specific data and ontology versions.
* **Portable Knowledge & Workspaces:** Package extracted knowledge, ontologies, embeddings, provenance, and source documents into **Context Cores**, or move entire workspaces between environments with `.tgx` bundles (`tg-export-workspace` / `tg-import-workspace`).

### 3. Intelligence, Governance & Observability Layer
* **Agent Orchestration:** Built-in orchestrator supporting **ReAct**, **Plan-then-Execute**, and **Supervisor** patterns across any LLM.
* **Fine-Grained Policy Enforcement:** Define access policies that evaluate every query and remote data lookup with a clear tri-state result—**Allowed**, **Filtered**, or **Violation**—across REST, SPARQL, GraphRAG, and remote connectors, publishing structured `policy.evaluation` audit events.
* **Fast Local Decisioning:** Run low-latency **Decision Scoring** (Laya on ONNX Runtime, ~35 ms/call) and auto-trained **Cloze Classification** (DistilBERT) for fast routing and classification without waiting on an LLM.
* **Full Auditability & Explainability:** Inspect exact extraction lineage and query-time reasoning traces via `tg-show-explain-trace`, `tg-show-extraction-provenance`, or direct queries.

### 4. App & UI Layer
* **Production APIs & Protocols:** Native **MCP server** (with bearer-token auth for agents), **SPARQL 1.1** (30+ built-in functions, streaming results), **REST**, **WebSocket**, **Python SDK**, and full `tg-*` CLI.
* **Enterprise Security:** Built-in IAM with JWT and API keys, workspace multi-tenancy, and fine-grained capabilities.
* **Ready-to-Ship TypeScript & React UI Stack:** Build production AI interfaces without writing boilerplate state or WebSocket plumbing:

| Package | Description |
| :--- | :--- |
| `@trustgraph/trustkit` | Shared UI component library and design system |
| `@trustgraph/client` | TypeScript client for TrustGraph APIs |
| `@trustgraph/react-provider` | React provider for TrustGraph WebSocket connections |
| `@trustgraph/react-state` | React state management hooks |
| `@trustgraph/portal` | Full portal application showcasing all workflows |

## Quickstart

No need to clone the repo unless you are building from source. TrustGraph deploys as a set of Docker containers. Configure it on the command line in one step:

```bash
npx @trustgraph/config
```

The config process generates an app config that can be run locally with Docker, Podman, or Minikube. It outputs:

* `deploy.zip` with either a `docker-compose.yaml` file for Docker/Podman or `resources.yaml` for Kubernetes
* Deployment instructions as `INSTALLATION.md`

For a browser-based configuration, try the [Configuration Terminal](https://config-ui.demo.trustgraph.ai/).

## Standards Support

| Standard | Use in TrustGraph |
| :--- | :--- |
| **RDF (incl. RDF-star & Named Graphs)** | Hypergraph data model, cross-dimensional relationships, versioning, business logic, process flows, language tags, and datatypes |
| **OWL / RDFS** | Versioned ontology classes and properties; domain, range, and subclass checks during extraction |
| **SHACL-AF** | Policy-based query filtering and remote data retrieval governance |
| **PROV-O** | Cross-graph extraction lineage and query-time reasoning traces |
| **SPARQL 1.1** | Querying knowledge, business logic, configurations, provenance, and policies across named graphs |
| **Turtle / TriG / N-Quads** | Import and export with named graph preservation |
| **MCP** | Agent integration |

## Integrations

* **LLMs:** All major LLM APIs, including OpenAI and compatible providers, Claude, Gemini (GCP and AI Studio), Near AI, AWS Bedrock, Azure, Mistral, Cohere, Ollama, vLLM, LM Studio, TGI, and llama.cpp
* **Messaging:** Apache Pulsar or RabbitMQ (Kafka experimental)
* **Storage:** Cassandra (hypergraph), Qdrant (vectors), S3-compatible object storage
* **Documents:** Docling decoder for PDF, DOCX, XLSX, PPTX, HTML, Markdown, and CSV
* **Deployment:** Docker / Podman Compose, Minikube, Azure AKS, GCP, AWS, Scaleway, OVHcloud; `amd64` and `arm64` images; Nvidia, AMD, and Intel GPU support
* **Security:** IAM with JWT and API keys, workspace multi-tenancy, fine-grained capabilities

## Getting Started with TrustGraph

- [**Getting Started Guides**](https://docs.trustgraph.ai/)
- [**Build an App**](https://docs.trustgraph.ai/build-an-app/)
- [**Developer APIs and CLI**](https://docs.trustgraph.ai/reference)
- [**Deployment Guides**](https://docs.trustgraph.ai/deployment)

## Contributing

[Developer's Guide](https://docs.trustgraph.ai/guides/building/introduction.html)

## License

TrustGraph is licensed under [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0).

```text
Copyright 2024-2026 TrustGraph

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

   [http://www.apache.org/licenses/LICENSE-2.0](http://www.apache.org/licenses/LICENSE-2.0)

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```

## Support & Community

* **Bug Reports & Feature Requests:** [Discord](https://discord.gg/sQMwkRz5GX)
* **Discussions & Questions:** [Discord](https://discord.gg/sQMwkRz5GX)
* **Documentation:** [Docs](https://docs.trustgraph.ai)
