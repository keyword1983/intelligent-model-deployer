import json
import sys
import os
import logging
import subprocess
import argparse
import yaml
import time
import re

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class K8sCurlClient:
    """A lightweight K8s client using curl via subprocess."""
    def __init__(self, namespace="frank-dev"):
        self.namespace = namespace
        self.token_path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
        self.ca_path = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
        self.api_server = "https://kubernetes.default.svc"
        
        if not os.path.exists(self.token_path):
            self.token_path = None
            self.ca_path = None
            logger.warning("ServiceAccount token not found, running in local/dev mode.")

    def _run_curl(self, method, url, data=None):
        # Dev mode: skip K8s API calls entirely when no ServiceAccount token exists
        if not self.token_path:
            logger.debug(f"Dev mode: skipping K8s API call to {url}")
            return ""
        try:
            cmd = ["curl", "-s", "-k", "--connect-timeout", "5", "-X", method, url]
            if self.token_path and os.path.exists(self.token_path):
                with open(self.token_path, 'r') as f:
                    token = f.read().strip()
                cmd.extend(["-H", f"Authorization: Bearer {token}"])
            if self.ca_path and os.path.exists(self.ca_path):
                cmd.extend(["--cacert", self.ca_path])
            
            if data:
                cmd.extend(["-H", "Content-Type: application/json", "-d", json.dumps(data)])
            
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            return result.stdout
        except Exception as e:
            raise Exception(f"K8s API Request failed: {str(e)}")

    def get_object(self, group, version, namespace, plural, name):
        url = f"{self.api_server}/apis/{group}/{version}/namespaces/{namespace}/{plural}/{name}"
        response = self._run_curl("GET", url)
        if not response or "not found" in response.lower() or "Error" in response:
            return None
        try:
            return json.loads(response)
        except:
            return None

    def list_cluster_custom_object(self, group, version, plural):
        url = f"{self.api_server}/apis/{group}/{version}/{plural}"
        response = self._run_curl("GET", url)
        if not response:
            return {}
        try:
            data = json.loads(response)
            if not isinstance(data, dict):
                return {}
            return data
        except:
            return {}

    def list_namespaced_custom_object(self, group, version, namespace, plural):
        url = f"{self.api_server}/apis/{group}/{version}/namespaces/{namespace}/{plural}"
        response = self._run_curl("GET", url)
        if not response:
            return {}
        try:
            data = json.loads(response)
            if not isinstance(data, dict):
                return {}
            return data
        except:
            return {}

    def create_namespaced_custom_object(self, group, version, namespace, plural, body):
        url = f"{self.api_server}/apis/{group}/{version}/namespaces/{namespace}/{plural}"
        response = self._run_curl("POST", url, data=body)
        if '"code": 409' in response or '"reason": "AlreadyExists"' in response:
            raise Exception("Resource already exists")
        return json.loads(response) if response else {}

    def replace_namespaced_custom_object(self, group, version, namespace, plural, name, body):
        url = f"{self.api_server}/apis/{group}/{version}/namespaces/{namespace}/{plural}/{name}"
        response = self._run_curl("PUT", url, data=body)
        if '"code": 409' in response or '"reason": "Conflict"' in response:
            raise Exception("Conflict: Object modified")
        return json.loads(response) if response else {}

    def delete_namespaced_custom_object(self, group, version, namespace, plural, name):
        url = f"{self.api_server}/apis/{group}/{version}/namespaces/{namespace}/{plural}/{name}"
        response = self._run_curl("DELETE", url)
        return response

class DeploymentToolkit:
    # Known hardware prefixes used in template filenames (e.g. vllm-a40-gemma-...)
    HARDWARE_PREFIXES = ["a40", "3090", "a100", "h100", "h200"]

    def __init__(self, namespace=None):
        # F2: Auto-detect namespace from ServiceAccount if not explicitly provided
        if namespace is None:
            ns_path = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"
            if os.path.exists(ns_path):
                with open(ns_path, 'r') as f:
                    namespace = f.read().strip()
                logger.info(f"Auto-detected namespace from ServiceAccount: {namespace}")
            else:
                namespace = "frank-dev"
                logger.info(f"ServiceAccount namespace not found, using default: {namespace}")
        self.namespace = namespace

        # F1: Use dynamic path based on __file__ instead of hardcoded path
        self.workspace_dir = os.path.dirname(os.path.abspath(__file__))
        self.template_dir = os.path.join(self.workspace_dir, "templates")
        self.bin_dir = os.path.join(self.workspace_dir, "bin")
        self.afsgenai_path = os.path.join(self.bin_dir, "afsgenai")
        self.k8s = K8sCurlClient(namespace)
        self.metrics_api_group = "metrics.core.asus.com"
        self.genai_api_group = "genai.asus.com"
        self.profile_api_group = "core.asus.com"

        self.FALLBACK_DB = {
            "gemma-3-4b-it": {
                "recommended_hardware": "NVIDIA-A40",
                "image": "vllm/vllm-openai:v0.15.0"
            }
        }

        # F7: Expanded parameter maps to support more common vLLM flags
        self.PARAM_TO_FLAG_MAP = {
            "max_model_len": "--max-model-len",
            "max_num_batched_tokens": "--max-num-batched-tokens",
            "max_num_seqs": "--max-num-seqs",
            "gpu_memory_utilization": "--gpu-memory-utilization",
            "dtype": "--dtype",
            "tensor_parallel_size": "--tensor-parallel-size",
            "model": "--model",
            "served_model_name": "--served-model-name",
        }

        self.PARAM_TO_ENV_MAP = {
            "max_model_len": "MAX_MODEL_LEN",
            "max_num_batched_tokens": "MAX_NUM_BATCHED_TOKENS",
            "max_num_seqs": "MAX_NUM_SEQS",
            "gpu_memory_utilization": "GPU_MEMORY_UTILIZATION",
            "tensor_parallel_size": "TPSIZE",
            "model": "MODEL",
            "served_model_name": "MODEL_NAME",
        }

    def _normalize(self, text):
        return re.sub(r'[^a-z0-9]', '', text.lower())

    def run_afsgenai(self, args_list):
        """Helper to run the local afsgenai binary."""
        cmd = [self.afsgenai_path] + args_list
        logger.info(f"Running afsgenai: {' '.join(cmd)}")
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            return result.stdout
        except subprocess.CalledProcessError as e:
            logger.error(f"afsgenai command failed: {e.stderr}")
            raise Exception(f"afsgenai error: {e.stderr}")
        except FileNotFoundError:
            raise Exception(f"afsgenai binary not found at {self.afsgenai_path}. Please ensure it is copied to the skill bin directory.")

    def get_model_flavor(self, flavor_name):
        """
        Atomic Action: Reads the details of a specific ModelFlavor resource.
        Useful for understanding the 'blueprint' or 'parameterized template' of a model.
        """
        logger.info(f"Fetching ModelFlavor: {flavor_name} in namespace: {self.namespace}")
        try:
            flavor = self.k8s.get_object(
                group=self.genai_api_group,
                version="v1",
                namespace=self.namespace,
                plural="modelflavors",
                name=flavor_name
            )
            if not flavor:
                return {"status": "error", "message": f"ModelFlavor '{flavor_name}' not found."}
            
            return {"status": "success", "data": flavor}
        except Exception as e:
            logger.error(f"Error getting ModelFlavor: {e}")
            return {"status": "error", "message": str(e)}

    def list_all_flavors(self, namespace=None):
        """List all ModelFlavor resources in the namespace."""
        ns = namespace or self.namespace
        logger.info(f"Listing all ModelFlavors in namespace: {ns}")
        try:
            response = self.k8s.list_namespaced_custom_object(
                self.genai_api_group, "v1", ns, "modelflavors"
            )
            items = response.get('items', [])
            flavors = []
            for item in items:
                meta = item.get('metadata', {})
                flavors.append({
                    "name": meta.get('name'),
                    "namespace": meta.get('namespace')
                })
            return flavors
        except Exception as e:
            logger.error(f"Error listing flavors: {e}")
            return []

    def search_deployment_candidates(self, model_name):
        candidates = []
        norm_target = self._normalize(model_name)

        if os.path.exists(self.template_dir):
            for filename in os.listdir(self.template_dir):
                # F3: Skip legacy subdirectory and non-template files
                if filename == "legacy":
                    continue
                if not (filename.startswith("vllm-") and filename.endswith(".yaml")):
                    continue
                stem = filename[5:-5]  # strip "vllm-" prefix and ".yaml" suffix
                norm_stem = self._normalize(stem)

                # F3: Also try stripping known hardware prefixes for better matching
                # e.g. "a40-gemma-4-e2b-it" -> "gemma-4-e2b-it"
                stripped_stem = stem
                for hw in self.HARDWARE_PREFIXES:
                    if stem.startswith(hw + "-"):
                        stripped_stem = stem[len(hw) + 1:]
                        break
                norm_stripped = self._normalize(stripped_stem)

                score = None
                if norm_stem == norm_target or norm_stripped == norm_target:
                    score = 1.0  # exact match
                elif norm_stripped in norm_target or norm_target in norm_stripped:
                    score = 0.85  # hardware-stripped partial match
                elif norm_stem in norm_target or norm_target in norm_stem:
                    score = 0.7   # raw stem partial match

                if score is not None:
                    candidates.append({"type": "template", "name": filename, "score": score})

        try:
            existing_objs = self.k8s.list_cluster_custom_object(self.genai_api_group, "v1", "modelservings")
            if existing_objs and 'items' in existing_objs:
                for obj in existing_objs.get('items', []):
                    res_name = obj['metadata']['name']
                    norm_res = self._normalize(res_name)
                    if norm_res == norm_target or norm_res in norm_target or norm_target in norm_res:
                        candidates.append({"type": "existing", "name": res_name, "score": 0.9})
        except Exception as e:
            logger.error(f"Error searching existing resources: {e}")

        return sorted(candidates, key=lambda x: x['score'], reverse=True)

    def get_gpu_quotas(self):
        logger.info("Fetching cluster GPU quotas...")
        try:
            response = self.k8s.list_cluster_custom_object(
                group=self.metrics_api_group,
                version="v1",
                plural="clustergpuquotas"
            )
            items = response.get('items', [])
            refined_items = []
            for item in items:
                gpu_type = item.get('gpuType')
                available_count = item.get('availableCount', 0)
                
                if gpu_type:
                    refined_items.append({
                        'gpuType': gpu_type,
                        'availableCount': available_count
                    })
            return refined_items
        except Exception as e:
            logger.error(f"Error fetching GPU quotas: {e}")
            return []

    def list_all_quotas(self):
        """Returns a list of all GPU types and their available counts."""
        return self.get_gpu_quotas()

    def list_all_deployments(self):
        """Returns a list of all ModelServing deployments and their current status."""
        logger.info("Fetching all ModelServing deployments...")
        try:
            # First try cluster-wide
            response = self.k8s.list_cluster_custom_object(self.genai_api_group, "v1", "modelservings")
            items = response.get('items', [])
            
            # If cluster-wide returns empty, try the specific namespace
            if not items:
                logger.info(f"Cluster-wide search empty, trying namespace: {self.namespace}")
                response = self.k8s.list_namespaced_custom_object(self.genai_api_group, "v1", self.namespace, "modelservings")
                items = response.get('items', [])

            deployments = []
            for item in items:
                meta = item.get('metadata', {})
                spec = item.get('spec', {})
                status = item.get('status', {})
                
                conditions = status.get('conditions', [])
                current_status = 'Unknown'
                if conditions:
                    for cond in conditions:
                        if cond.get('type') == 'Ready':
                            current_status = cond.get('status', 'Unknown')
                            break
                    if current_status == 'Unknown':
                        current_status = conditions[0].get('status', 'Unknown')

                deployments.append({
                    "name": meta.get('name'),
                    "namespace": meta.get('namespace'),
                    "status": current_status,
                    "readyReplicas": status.get('readyReplicas', 0),
                    "replicas": status.get('replicas', 0),
                    "gpuType": spec.get('engine', {}).get('resourceProfile', 'Unknown')
                })
            return deployments
        except Exception as e:
            logger.error(f"Error listing deployments: {e}")
            return []

    def check_hardware_availability(self, hardware_type):
        try:
            quotas = self.list_all_quotas()
            for q in quotas:
                if q.get('gpuType') == hardware_type:
                    return q.get('availableCount', 0) > 0
            return False
        except Exception as e:
            logger.error(f"Error checking quota: {e}")
            return False

    def get_resource_profile(self, hardware_type):
        try:
            profiles = self.k8s.list_cluster_custom_object(self.profile_api_group, "v1", "resourceprofiles")
            for p in profiles.get('items', []):
                if p['metadata']['name'] == hardware_type:
                    return p['metadata']['name']
            for p in profiles.get('items', []):
                if p['spec'].get('gpuType') == hardware_type:
                    return p['metadata']['name']
            return None
        except Exception as e:
            logger.error(f"Error finding profile: {e}")
            return None

    def synthesize_payload(self, model_name, candidate, hardware_profile, custom_params=None):
        # B1: Guard against None to avoid TypeError in FALLBACK_DB check below
        if custom_params is None:
            custom_params = {}
        payload = {}
        resource_name = f"vllm-{model_name.replace('/', '-')}"
        
        if candidate['type'] == 'template':
            template_path = os.path.join(self.template_dir, candidate['name'])
            with open(template_path, 'r') as f:
                payload = yaml.safe_load(f)
        elif candidate['type'] == 'existing':
            existing = self.k8s.get_object(self.genai_api_group, "v1", self.namespace, "modelservings", candidate['name'])
            if existing:
                payload = existing
                for key in ['resourceVersion', 'uid', 'creationTimestamp', 'managedFields']:
                    payload['metadata'].pop(key, None)
            else:
                raise Exception(f"Existing resource {candidate['name']} vanished.")
        else:
            payload = {
                "apiVersion": f"{self.genai_api_group}/v1",
                "kind": "ModelServing",
                "metadata": {"name": resource_name, "namespace": self.namespace},
                "spec": {
                    "engine": {
                        "properties": {
                            "image": "vllm/vllm-openai:v0.15.0",
                            "command": ["python3", "-m", "vllm.entrypoints.openai.api_server"],
                            "env": []
                        }
                    }
                }
            }

        if 'spec' in payload and 'engine' in payload['spec']:
            payload['spec']['engine']['resourceProfile'] = hardware_profile

        if custom_params:
            # Handle namespace override explicitly
            if 'namespace' in custom_params:
                if 'metadata' not in payload:
                    payload['metadata'] = {}
                payload['metadata']['namespace'] = custom_params.pop('namespace')

            engine_spec = payload['spec'].get('engine', {})
            props = engine_spec.get('properties', {})
            
            if "command" in props:
                new_cmd = list(props["command"])
                for k, flag in self.PARAM_TO_FLAG_MAP.items():
                    if k in custom_params:
                        idx = -1
                        for i, item in enumerate(new_cmd):
                            if item == flag: 
                                idx = i
                                break
                        if idx != -1 and idx + 1 < len(new_cmd):
                            new_cmd[idx+1] = str(custom_params[k])
                        else:
                            new_cmd.extend([flag, str(custom_params[k])])
                props["command"] = new_cmd

            if "env" in props:
                new_env = []
                updated_keys = set()
                for item in props["env"]:
                    e_name = item.get("name")
                    changed = False
                    for k, env_name in self.PARAM_TO_ENV_MAP.items():
                        if e_name == env_name and k in custom_params:
                            item["value"] = str(custom_params[k])
                            updated_keys.add(k)
                            changed = True
                            break
                    new_env.append(item)
                for k, env_name in self.PARAM_TO_ENV_MAP.items():
                    if k in custom_params and k not in updated_keys:
                        new_env.append({"name": env_name, "value": str(custom_params[k])})
                props["env"] = new_env

            # F7: Handle "image" as a special direct property override
            if "image" in custom_params:
                props["image"] = custom_params["image"]

            for k, v in custom_params.items():
                if k not in self.PARAM_TO_FLAG_MAP and k not in self.PARAM_TO_ENV_MAP and k != "image":
                    props[k] = v

        # Apply FALLBACK_DB image only if user did not explicitly provide one
        if model_name in self.FALLBACK_DB:
            fb_img = self.FALLBACK_DB[model_name].get("image")
            if fb_img and "image" not in custom_params:
                payload["spec"]["engine"]["properties"]["image"] = fb_img

        return payload

    def execute_deployment(self, payload):
        resource_name = payload['metadata']['name']
        # F6: Use the namespace from the payload (may have been overridden via custom_params)
        target_ns = payload['metadata'].get('namespace', self.namespace)
        max_retries = 3
        retry_delay = 2

        for attempt in range(max_retries):
            try:
                existing = self.k8s.get_object(self.genai_api_group, "v1", target_ns, "modelservings", resource_name)
                if not existing:
                    resp = self.k8s.create_namespaced_custom_object(
                        self.genai_api_group, "v1", target_ns, "modelservings", payload
                    )
                    return {"status": "success", "mode": "create", "data": resp}
                else:
                    payload['metadata']['resourceVersion'] = existing['metadata']['resourceVersion']
                    resp = self.k8s.replace_namespaced_custom_object(
                        self.genai_api_group, "v1", target_ns, "modelservings", resource_name, payload
                    )
                    return {"status": "success", "mode": "replace", "data": resp}
            except Exception as e:
                if "Conflict" in str(e) and attempt < max_retries - 1:
                    time.sleep(retry_delay)
                    retry_delay *= 2
                    continue
                else:
                    raise e

    def delete_deployment(self, resource_name):
        """Deletes the specified ModelServing resource."""
        logger.info(f"Deleting ModelServing: {resource_name} in namespace: {self.namespace}")
        try:
            resp = self.k8s.delete_namespaced_custom_object(
                self.genai_api_group, "v1", self.namespace, "modelservings", resource_name
            )
            return {"status": "success", "mode": "delete", "data": resp}
        except Exception as e:
            logger.error(f"Error deleting deployment: {e}")
            raise e

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")

    p_search = subparsers.add_parser("search_candidates")
    p_search.add_argument("model_name")

    p_check = subparsers.add_parser("check_quota")
    p_check.add_argument("hardware_type")

    p_list_all = subparsers.add_parser("list_all_quotas")
    p_list_deps = subparsers.add_parser("list_deployments")

    p_profile = subparsers.add_parser("get_profile")
    p_profile.add_argument("hardware_type")

    p_synth = subparsers.add_parser("synthesize")
    p_synth.add_argument("model_name")
    p_synth.add_argument("candidate_type")
    p_synth.add_argument("candidate_name")
    p_synth.add_argument("hardware_profile")
    p_synth.add_argument("--params", default="{}")

    p_exec = subparsers.add_parser("execute")
    p_exec.add_argument("payload_json")

    p_del = subparsers.add_parser("delete")
    p_del.add_argument("resource_name")

    p_get_flavor = subparsers.add_parser("get_flavor")
    p_get_flavor.add_argument("flavor_name")

    p_list_flavors = subparsers.add_parser("list_flavors")
    p_list_flavors.add_argument("--namespace", default="frank-dev")

    p_afs_deploy = subparsers.add_parser("afsgenai_deploy")
    p_afs_deploy.add_argument("name")
    p_afs_deploy.add_argument("--model-artifact")
    p_afs_deploy.add_argument("--model-flavor")
    p_afs_deploy.add_argument("--namespace", default="frank-dev")
    p_afs_deploy.add_argument("--resource-profile")

    args = parser.parse_args()
    toolkit = DeploymentToolkit()

    try:
        if args.command == "search_candidates":
            print(json.dumps(toolkit.search_deployment_candidates(args.model_name), indent=2))
        elif args.command == "check_quota":
            print(json.dumps({"available": toolkit.check_hardware_availability(args.hardware_type)}))
        elif args.command == "list_all_quotas":
            print(json.dumps(toolkit.list_all_quotas(), indent=2))
        elif args.command == "list_deployments":
            print(json.dumps(toolkit.list_all_deployments(), indent=2))
        elif args.command == "get_profile":
            print(json.dumps({"profile": toolkit.get_resource_profile(args.hardware_type)}))
        elif args.command == "synthesize":
            custom = json.loads(args.params)
            candidate = {"type": args.candidate_type, "name": args.candidate_name}
            print(json.dumps(toolkit.synthesize_payload(args.model_name, candidate, args.hardware_profile, custom), indent=2))
        elif args.command == "execute":
            payload = json.loads(args.payload_json)
            print(json.dumps(toolkit.execute_deployment(payload), indent=2))
        elif args.command == "delete":
            print(json.dumps(toolkit.delete_deployment(args.resource_name), indent=2))
        elif args.command == "get_flavor":
            print(json.dumps(toolkit.get_model_flavor(args.flavor_name), indent=2))
        elif args.command == "list_flavors":
            print(json.dumps(toolkit.list_all_flavors(namespace=args.namespace), indent=2))
        elif args.command == "afsgenai_deploy":
            cmd_args = ["modelserving", "create", args.name]
            if args.model_artifact:
                cmd_args.extend(["--model-artifact", args.model_artifact])
            if args.model_flavor:
                cmd_args.extend(["--model-flavor", args.model_flavor])
            if args.namespace:
                cmd_args.extend(["--namespace", args.namespace])
            if args.resource_profile:
                cmd_args.extend(["--resource-profile", args.resource_profile])
            print(toolkit.run_afsgenai(cmd_args))
    except Exception as e:
        print(json.dumps({"status": "error", "message": str(e)}))
        sys.exit(1)
