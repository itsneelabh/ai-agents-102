from __future__ import annotations

import unittest

from pydantic import ValidationError

from demo_common.mcp_output_models import GetPodStatusResult, ListWorkloadsResult


class MCPOutputModelTests(unittest.TestCase):
    def test_workload_schema_describes_the_complete_result(self) -> None:
        schema = ListWorkloadsResult.model_json_schema()

        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]), {"namespace", "workloads"})
        self.assertEqual(
            set(schema["$defs"]["Workload"]["properties"]),
            {
                "name",
                "desired_replicas",
                "ready_replicas",
                "available_replicas",
                "healthy",
                "images",
            },
        )

    def test_pod_schema_describes_nested_container_results(self) -> None:
        schema = GetPodStatusResult.model_json_schema()

        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]), {"namespace", "label_selector", "pods"})
        self.assertEqual(
            set(schema["$defs"]["PodStatus"]["properties"]),
            {"name", "phase", "node", "ready", "total_restarts", "containers"},
        )
        self.assertEqual(
            set(schema["$defs"]["ContainerStatus"]["properties"]),
            {"name", "ready", "restart_count", "image"},
        )

    def test_undeclared_result_fields_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ListWorkloadsResult.model_validate(
                {
                    "namespace": "mcp-stateless-demo",
                    "workloads": [],
                    "unexpected": True,
                }
            )


if __name__ == "__main__":
    unittest.main()
