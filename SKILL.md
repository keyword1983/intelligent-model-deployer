---
name: intelligent-model-deployer
description: A high-level Agentic skill for deploying and managing LLM serving instances on the ASUS GenAI Kubernetes cluster.
---

# Intelligent Model Deployer Skill

## Description
A high-level Agentic skill for deploying and managing LLM serving instances on the ASUS GenAI Kubernetes cluster. Instead of a single command, this skill provides a suite of **Atomic Tools** that allow an LLM Agent to reason through the deployment lifecycle, from hardware discovery to robust conflict-aware execution.

## Agent Workflow (ReAct Pattern)

When a user requests a deployment, you should not attempt to "guess" a command. Instead, follow this reasoning loop:

1.  **Identify & Search**: Use `search_candidates` to find the best matching Template or existing `ModelServing` resource.
2.  **Verify Hardware**: Use `check_quota` to ensure the requested GPU type is actually available. If unknown or all seem full, use `list_all_quotas` to find what *is* available.
3.  **Resolve Profile**: Use `get_profile` to find the correct K8s `ResourceProfile` name for the chosen hardware.
4.  **Analyze Blueprint**: Use `get_flavor` to read the `ModelFlavor` specification. Understand the "parameterized template" (the command structure and required environment variables) that needs to be filled.
5.  **Synthesize**: Use `synthesize` to merge the chosen candidate, hardware profile, and any `custom_params` (derived from the Flavor blueprint) into a valid K8s payload.
6.  **Execute**: Use `execute` to perform the final `POST/PUT` operation.

**ALTERNATIVE PATH: DIRECT CLI DEPLOYMENT**
If the user provides a specific `model-artifact` and `model-flavor` and wants a standard deployment, you can use the `afsgenai_deploy` tool to skip the synthesis reasoning and go straight to execution.

## Atomic Tools Reference

### 🔍 `search_candidates <model_name>`
* **Purpose**: Finds the best starting point for deployment.
* **Returns**: A ranked list of `template` (YAML files) or `existing` (running resources) with a confidence score.
* **Scoring**: `1.0` = exact match, `0.9` = existing resource match, `0.85` = hardware-prefix-stripped match, `0.7` = partial match.
* **Template matching**: Hardware prefixes in filenames (e.g. `vllm-a40-`, `vllm-3090-`) are automatically stripped during matching, so searching `gemma-4-e2b` will correctly match `vllm-a40-gemma-4-e2b-it.yaml`.
* **When to use**: At the very beginning of any deployment task.

### ⚖️ `check_quota <hardware_type>`
* **Purpose**: Verifies if the requested GPU (e.g., `NVIDIA-A40`) has `availableCount > 0`.
* **Returns**: `{"available": true/false}`.
* **When to use**: Before synthesizing a payload to prevent invalid/pending deployments.

### 📊 `list_all_quotas`
* **Purpose**: Provides a global view of all GPU types and their current available counts.
* **Returns**: A list of `{"gpuType": string, "availableCount": int}`.
* **When to use**: When the user asks "what hardware is available?" or when your previous quota checks failed and you need to find an alternative.

### 🆔 `get_profile <hardware_type>`
* **Purpose**: Maps a hardware name to its official Kubernetes `ResourceProfile` name.
* **Returns**: The profile name (e.g., `a40-1gpu`).
* **When to use**: After confirming quota is available.

### 🔍 `get_flavor <flavor_name>`
* **Purpose**: The "Observer". Reads the complete specification of an existing `ModelFlavor`.
* **Returns**: A JSON object containing the `spec` (Template, resourceProfile, etc.).
* **When to use**: When you need to inspect the exact engine settings, image, or environment variables of a specific flavor to understand its parameterized blueprint.

### 🧩 `synthesize <model_name> <candidate_type> <candidate_name> <hardware_profile> [--params '<json>']`
* **Purpose**: The "Assembler". It performs deep inheritance and parameter injection.
* **Parameters**:
    * `candidate_type`: Either `template` or `existing`.
    * `candidate_name`: The name returned by `search_candidates`.
    * `hardware_profile`: The profile returned by `get_profile`.
    * `--params`: A JSON string of overrides. Supported keys:

| Key | Effect | Example |
|-----|--------|---------|
| `max_model_len` | Sets `--max-model-len` flag and `MAX_MODEL_LEN` env | `32768` |
| `max_num_batched_tokens` | Sets `--max-num-batched-tokens` and `MAX_NUM_BATCHED_TOKENS` env | `16384` |
| `max_num_seqs` | Sets `--max-num-seqs` and `MAX_NUM_SEQS` env | `8` |
| `gpu_memory_utilization` | Sets `--gpu-memory-utilization` and `GPU_MEMORY_UTILIZATION` env | `0.9` |
| `dtype` | Sets `--dtype` flag | `"bfloat16"` |
| `tensor_parallel_size` | Sets `--tensor-parallel-size` flag and `TPSIZE` env | `2` |
| `model` | Sets `--model` flag and `MODEL` env | `"local://gemma-4-E2B-it"` |
| `served_model_name` | Sets `--served-model-name` flag and `MODEL_NAME` env | `"gemma-4-e2b"` |
| `image` | Sets container image directly | `"vllm/vllm-openai:v0.19.0"` |
| `namespace` | Overrides target K8s namespace | `"prod-ns"` |
| *(any other key)* | Written directly to `engine.properties` | `"trust_remote_code": true` |

* **When to use**: Once you have decided on the "What" (candidate) and the "Where" (profile).

### 📋 `list_deployments`
* **Purpose**: Provides a real-time overview of all currently deployed `ModelServing` resources.
* **Returns**: A list of `{"name": string, "namespace": string, "status": string, "readyReplicas": int, "replicas": int, "gpuType": string}`.
* **When to use**: When the user asks "what is currently running?", "check my deployments", or "what is the status of the models?".

### 🚀 `execute <payload_json>`
* **Purpose**: The "Doer". Performs the actual K8s API call.
* **Features**: Handles `409 Conflict` (resource modified) via automatic exponential backoff.
* **When to use**: Only after `synthesize` has produced a complete payload.

### 🛠️ `afsgenai_deploy <name> --model-artifact <artifact> --model-flavor <flavor> [--namespace <ns>] [--resource-profile <profile>]`
* **Purpose**: A high-level CLI wrapper for creating `ModelServing` resources via the `afsgenai` tool.
* **When to use**: When you have all the required components (Artifact, Flavor, and optionally Profile) and want to trigger a standard deployment using the official CLI.
* **Note**: This tool follows the "Direct Execution" path (regenerates ModelServing from Flavor) rather than the "Synthesize" path (modifies existing template).

## Capabilities & Logic Rules

* **Deep Parameter Inheritance**: If `custom_params` are provided, they will be injected into both CLI `--flags` and Environment Variables `ENV_NAMES`.
* **Image Override**: Set `image` in `custom_params` to override the container image directly. If not provided, the deployer may apply a `FALLBACK_DB` image for known models.
* **Conflict Resolution**: Do not worry about `resourceVersion` conflicts; the `execute` tool handles retries automatically.
* **Family-Awareness**: If a template is missing, you may use `search_candidates` to find a similar model in the same family (e.g., using a `llama-3-8b` template for a `llama-3-70b` deployment) to inherit core settings.
* **Namespace Auto-Detection**: When running inside a Kubernetes pod, the deployer automatically detects its namespace from the ServiceAccount. In local/dev mode, it defaults to `frank-dev`.
* **Two Deployment Paths**:
  * **Template Path**: Use an existing YAML template as the base, then apply overrides via `synthesize` + `execute`.
  * **afsgenai Path**: Regenerate a fresh `ModelServing` from `ModelFlavor` + `ModelArtifact` + `ResourceProfile` via `afsgenai_deploy`.

## Example Reasoning Path

**User**: "Deploy gemma4-e2b on A40"

1.  **Thought**: I need to find a template or existing resource for `gemma4-e2b`.
2.  **Action**: `search_candidates gemma4-e2b` $\rightarrow$ *Returns `{"type": "template", "name": "vllm-a40-gemma-4-e2b-it.yaml", "score": 0.85}`*
3.  **Thought**: Found a template with hardware prefix stripped match. Now I must check if A40 has capacity.
4.  **Action**: `check_quota NVIDIA-A40` $\rightarrow$ *Returns `{"available": true}`*
5.  **Thought**: Quota is good. Now I need the official profile name for A40.
6.  **Action**: `get_profile NVIDIA-A40` $\rightarrow$ *Returns `{"profile": "a40-1gpu"}`*
7.  **Thought**: I have the candidate, the profile, and the quota is confirmed. I should check the flavor blueprint to see what variables I need to fill.
8.  **Action**: `get_flavor gemma4-e2b-vllm-flavor` $\rightarrow$ *Returns the blueprint (e.g., needs MODEL, TPSIZE, etc.)*
9.  **Thought**: I have the blueprint and the target model name. Time to synthesize.
10. **Action**: `synthesize gemma4-e2b template vllm-a40-gemma-4-e2b-it.yaml a40-1gpu --params '{"model": "local://gemma-4-E2B-it", "tensor_parallel_size": 1}'` $\rightarrow$ *Returns full JSON payload*
11. **Thought**: Payload is ready. Executing deployment.
12. **Action**: `execute <payload_json>`
13. **Final Response**: "Deployment of gemma4-e2b on A40 successful!"
