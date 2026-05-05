#!/bin/bash
# test_deployer_skill.sh
# Test suite for the Intelligent Model Deployer skill.
# Works in both local/dev mode (no K8s) and in-cluster mode.

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
NC='\033[0m'

# Resolve deployer path relative to this script
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOYER_PATH="${SCRIPT_DIR}/deployer.py"
TOKEN_PATH="/var/run/secrets/kubernetes.io/serviceaccount/token"

PASS=0
FAIL=0
SKIP=0

log()  { echo -e "${BLUE}[INFO]${NC}  $1"; }
pass() { echo -e "${GREEN}[PASS]${NC}  $1"; PASS=$((PASS+1)); }
fail() { echo -e "${RED}[FAIL]${NC}  $1"; FAIL=$((FAIL+1)); }
skip() { echo -e "${YELLOW}[SKIP]${NC}  $1 (requires K8s ServiceAccount)"; SKIP=$((SKIP+1)); }

is_k8s() { [ -f "$TOKEN_PATH" ]; }

run_deployer() { python3 "$DEPLOYER_PATH" "$@" 2>/dev/null; }

echo "===================================================="
echo "🚀 Intelligent Model Deployer Skill — Test Suite"
echo "===================================================="
echo

# ------------------------------------------------------------------
# TEST 1: search_candidates — local template scan (no K8s needed)
# ------------------------------------------------------------------
log "Test 1: search_candidates (local template scan)"
RESULT=$(run_deployer search_candidates gemma-4-e2b)
if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert isinstance(d,list)" 2>/dev/null; then
    pass "search_candidates returns a JSON list"
    # Verify hardware-prefix stripped matching works (F3)
    if echo "$RESULT" | grep -q 'vllm-a40-gemma-4-e2b'; then
        pass "search_candidates correctly matches template with hardware prefix (vllm-a40-gemma-4-e2b-it.yaml)"
    else
        fail "search_candidates did NOT match vllm-a40-gemma-4-e2b template — F3 fix may be broken"
    fi
else
    fail "search_candidates did not return a valid JSON list (got: $RESULT)"
fi
echo

# ------------------------------------------------------------------
# TEST 2: search_candidates — legacy templates must NOT appear
# ------------------------------------------------------------------
log "Test 2: search_candidates should not return legacy templates"
RESULT=$(run_deployer search_candidates test)
if echo "$RESULT" | grep -q 'vllm-test.yaml'; then
    fail "search_candidates returned vllm-test.yaml (legacy template should be excluded)"
else
    pass "Legacy template vllm-test.yaml correctly excluded from results"
fi
echo

# ------------------------------------------------------------------
# TEST 3: synthesize — template path (no K8s needed)
# ------------------------------------------------------------------
log "Test 3: synthesize with template candidate"
TEMPLATE_NAME=$(ls "${SCRIPT_DIR}/templates/" | grep '^vllm-' | grep '\.yaml$' | head -1)
if [ -z "$TEMPLATE_NAME" ]; then
    fail "No templates found in templates/ directory"
else
    RESULT=$(run_deployer synthesize test-model template "$TEMPLATE_NAME" a40-1gpu --params '{"max_model_len": 8192}')
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'apiVersion' in d" 2>/dev/null; then
        pass "synthesize returns valid ModelServing JSON (apiVersion present)"
    else
        fail "synthesize did not return valid JSON with apiVersion (got: ${RESULT:0:200})"
    fi

    # Verify max_model_len was injected
    if echo "$RESULT" | grep -q '8192'; then
        pass "synthesize correctly injected max_model_len=8192 into payload"
    else
        fail "synthesize did NOT inject max_model_len into payload"
    fi

    # Verify hardware profile was set
    if echo "$RESULT" | grep -q 'a40-1gpu'; then
        pass "synthesize correctly set resourceProfile to a40-1gpu"
    else
        fail "synthesize did NOT set resourceProfile"
    fi
fi
echo

# ------------------------------------------------------------------
# TEST 4: synthesize — no --params (B1 None guard)
# ------------------------------------------------------------------
log "Test 4: synthesize with no --params (B1 None guard)"
if [ -n "$TEMPLATE_NAME" ]; then
    RESULT=$(run_deployer synthesize test-model template "$TEMPLATE_NAME" a40-1gpu)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'apiVersion' in d" 2>/dev/null; then
        pass "synthesize works without --params (B1 None guard OK)"
    else
        fail "synthesize crashed without --params — B1 fix may be broken (got: ${RESULT:0:200})"
    fi
fi
echo

# ------------------------------------------------------------------
# TEST 5: synthesize — expanded params (F7: dtype, tensor_parallel_size, image)
# ------------------------------------------------------------------
log "Test 5: synthesize with expanded params (dtype, tensor_parallel_size, image)"
if [ -n "$TEMPLATE_NAME" ]; then
    RESULT=$(run_deployer synthesize test-model template "$TEMPLATE_NAME" a40-2gpu \
        --params '{"dtype": "float16", "tensor_parallel_size": 2, "image": "vllm/vllm-openai:v0.19.0"}')
    if echo "$RESULT" | grep -q 'float16'; then
        pass "synthesize correctly injected dtype=float16 (F7)"
    else
        fail "synthesize did NOT inject dtype — F7 fix may be broken"
    fi
    if echo "$RESULT" | grep -q 'v0.19.0'; then
        pass "synthesize correctly set image override (F7 image special case)"
    else
        fail "synthesize did NOT set image — F7 image special case may be broken"
    fi
fi
echo

# ------------------------------------------------------------------
# TEST 6: get_flavor — graceful error handling
# ------------------------------------------------------------------
log "Test 6: get_flavor error handling"
if is_k8s; then
    RESULT=$(run_deployer get_flavor non-existent-flavor-xyz)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'status' in d" 2>/dev/null; then
        pass "get_flavor returns JSON with 'status' key on error"
    else
        fail "get_flavor did not return structured JSON on error"
    fi
else
    skip "get_flavor (requires K8s to query)"
fi
echo

# ------------------------------------------------------------------
# TEST 7: list_all_quotas — K8s dependent
# ------------------------------------------------------------------
log "Test 7: list_all_quotas"
if is_k8s; then
    RESULT=$(run_deployer list_all_quotas)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert isinstance(d,list)" 2>/dev/null; then
        pass "list_all_quotas returns a JSON list"
    else
        fail "list_all_quotas did not return a JSON list"
    fi
else
    skip "list_all_quotas (requires K8s ClusterGPUQuota)"
fi
echo

# ------------------------------------------------------------------
# TEST 8: list_deployments — K8s dependent
# ------------------------------------------------------------------
log "Test 8: list_deployments"
if is_k8s; then
    RESULT=$(run_deployer list_deployments)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert isinstance(d,list)" 2>/dev/null; then
        pass "list_deployments returns a JSON list"
    else
        fail "list_deployments did not return a JSON list"
    fi
else
    skip "list_deployments (requires K8s)"
fi
echo

# ------------------------------------------------------------------
# TEST 9: get_profile — K8s dependent
# ------------------------------------------------------------------
log "Test 9: get_profile"
if is_k8s; then
    RESULT=$(run_deployer get_profile NVIDIA-A40)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'profile' in d" 2>/dev/null; then
        pass "get_profile returns JSON with 'profile' key"
    else
        fail "get_profile did not return expected JSON"
    fi
else
    skip "get_profile (requires K8s ResourceProfile)"
fi
echo

# ------------------------------------------------------------------
# TEST 10: list_flavors — K8s dependent
# ------------------------------------------------------------------
log "Test 10: list_flavors"
if is_k8s; then
    RESULT=$(run_deployer list_flavors)
    if echo "$RESULT" | python3 -c "import sys,json; d=json.load(sys.stdin); assert isinstance(d,list)" 2>/dev/null; then
        pass "list_flavors returns a JSON list"
    else
        fail "list_flavors did not return a JSON list"
    fi
else
    skip "list_flavors (requires K8s ModelFlavor)"
fi
echo

# ------------------------------------------------------------------
# TEST 11: Error handling — unknown command exits non-zero
# ------------------------------------------------------------------
log "Test 11: Error handling — unknown subcommand"
set +e
run_deployer invalid_command_xyz > /dev/null 2>&1
EXIT_CODE=$?
set -e
if [ "$EXIT_CODE" -ne 0 ]; then
    pass "Invalid command correctly exits with non-zero code (exit: $EXIT_CODE)"
else
    fail "Invalid command should exit non-zero but exited 0"
fi
echo

# ------------------------------------------------------------------
# Summary
# ------------------------------------------------------------------
echo "===================================================="
echo -e "  Results: ${GREEN}${PASS} passed${NC}, ${RED}${FAIL} failed${NC}, ${YELLOW}${SKIP} skipped${NC}"
echo "===================================================="

if [ "$FAIL" -gt 0 ]; then
    echo -e "${RED}❌ Test suite FAILED${NC}"
    exit 1
else
    echo -e "${GREEN}✅ Test suite PASSED${NC}"
    exit 0
fi