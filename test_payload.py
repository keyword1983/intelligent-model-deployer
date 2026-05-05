#!/usr/bin/env python3
"""Logic validation test for DeploymentToolkit.synthesize_payload."""
import sys
import os
import yaml
import json

# Resolve deployer path dynamically based on this file's location
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from deployer import DeploymentToolkit


def run_test():
    print("🚀 Starting Logic Validation Test...\n")

    # 1. Setup: Create a temporary complex template for testing
    template_dir = os.path.join(SCRIPT_DIR, "templates")
    os.makedirs(template_dir, exist_ok=True)

    test_model_name = "test-complex-model"
    template_filename = f"vllm-{test_model_name}.yaml"
    template_path = os.path.join(template_dir, template_filename)

    complex_template = {
        "apiVersion": "genai.asus.com/v1",
        "kind": "ModelServing",
        "metadata": {"name": f"vllm-{test_model_name}"},
        "spec": {
            "engine": {
                "properties": {
                    "image": "vllm/vllm-openai:v0.9.0.1",
                    "command": [
                        "python3", "-m", "vllm.entrypoints.openai.api_server",
                        "--max-model-len", "8192",
                        "--async-scheduling",
                        "--reasoning-parser", "deepseek",
                        "--gpu-memory-utilization", "0.8"
                    ],
                    "env": [
                        {"name": "MAX_MODEL_LEN", "value": "8192"},
                        {"name": "OTHER_VAR", "value": "keep-me"}
                    ]
                }
            }
        }
    }

    with open(template_path, "w") as f:
        yaml.dump(complex_template, f)

    # 2. Initialize DeploymentToolkit (correct class name)
    toolkit = DeploymentToolkit(namespace="test-ns")

    # 3. Define custom parameters
    custom_params = {
        "max_model_len": 16384,
        "gpu_memory_utilization": 0.9,
        "new_custom_flag": "some-value"  # Should go directly to properties
    }

    print(f"--- Testing Model: {test_model_name} ---")
    print(f"Template Command: {complex_template['spec']['engine']['properties']['command']}")
    print(f"Custom Params: {custom_params}\n")

    # 4. Execute synthesize_payload (correct method name)
    candidate = {"type": "template", "name": template_filename}
    payload = toolkit.synthesize_payload(
        model_name=test_model_name,
        candidate=candidate,
        hardware_profile="a40-1gpu",
        custom_params=custom_params
    )

    # 5. Assertions
    properties = payload["spec"]["engine"]["properties"]
    command = properties["command"]
    env = properties["env"]

    print("--- Verification Results ---")
    success = True

    # A. --max-model-len updated
    try:
        idx = command.index("--max-model-len")
        if str(command[idx + 1]) == "16384":
            print("✅ [PASS] --max-model-len updated correctly.")
        else:
            print(f"❌ [FAIL] --max-model-len NOT updated. Got: {command[idx + 1]}")
            success = False
    except ValueError:
        print("❌ [FAIL] --max-model-len flag not found in command.")
        success = False

    # B. --gpu-memory-utilization updated
    try:
        idx = command.index("--gpu-memory-utilization")
        if str(command[idx + 1]) == "0.9":
            print("✅ [PASS] --gpu-memory-utilization updated correctly.")
        else:
            print(f"❌ [FAIL] --gpu-memory-utilization NOT updated. Got: {command[idx + 1]}")
            success = False
    except ValueError:
        print("❌ [FAIL] --gpu-memory-utilization flag not found in command.")
        success = False

    # C. Critical flags preserved
    if "--async-scheduling" in command and "--reasoning-parser" in command:
        print("✅ [PASS] Critical flags (--async-scheduling, --reasoning-parser) preserved.")
    else:
        print(f"❌ [FAIL] Critical flags were LOST! Command: {command}")
        success = False

    # D. ENV variable MAX_MODEL_LEN updated
    env_map = {e["name"]: e["value"] for e in env}
    if env_map.get("MAX_MODEL_LEN") == "16384":
        print("✅ [PASS] Env variable MAX_MODEL_LEN updated correctly.")
    else:
        print(f"❌ [FAIL] Env variable MAX_MODEL_LEN NOT updated. Current: {env_map.get('MAX_MODEL_LEN')}")
        success = False

    # E. Non-targeted env variable preserved
    if "OTHER_VAR" in env_map:
        print("✅ [PASS] Non-targeted env variable (OTHER_VAR) preserved.")
    else:
        print(f"❌ [FAIL] Non-targeted env variable LOST! Env: {env}")
        success = False

    # F. Direct property override
    if properties.get("new_custom_flag") == "some-value":
        print("✅ [PASS] Direct property override (new_custom_flag) worked.")
    else:
        print(f"❌ [FAIL] Direct property override failed. Got: {properties.get('new_custom_flag')}")
        success = False

    # G. resourceProfile set correctly
    if payload["spec"]["engine"].get("resourceProfile") == "a40-1gpu":
        print("✅ [PASS] resourceProfile set to a40-1gpu correctly.")
    else:
        print(f"❌ [FAIL] resourceProfile NOT set. Got: {payload['spec']['engine'].get('resourceProfile')}")
        success = False

    # H. B1 guard: synthesize_payload with None custom_params should not crash
    try:
        payload_no_params = toolkit.synthesize_payload(
            model_name=test_model_name,
            candidate=candidate,
            hardware_profile="a40-1gpu",
            custom_params=None
        )
        print("✅ [PASS] B1: synthesize_payload with custom_params=None does not crash.")
    except TypeError as e:
        print(f"❌ [FAIL] B1: synthesize_payload crashed with custom_params=None: {e}")
        success = False

    # Cleanup temp template
    os.remove(template_path)

    print("\n" + ("=" * 40))
    if success:
        print("🎉 FINAL RESULT: ALL LOGIC TESTS PASSED!")
        sys.exit(0)
    else:
        print("💀 FINAL RESULT: LOGIC TESTS FAILED!")
        sys.exit(1)


if __name__ == "__main__":
    run_test()