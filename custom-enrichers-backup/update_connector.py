import re

with open('flowsint-enrichers/src/flowsint_enrichers/n8n/connector.py', 'r') as f:
    content = f.read()

new_postprocess = """    def postprocess(self, results: List[OutputType], original_input: List[InputType]) -> List[OutputType]:
        Logger.success(
            self.sketch_id, {"message": f"n8n connector results: {json.dumps(results)}"}
        )
        
        from flowsint_types.registry import get_type
        
        # Check if the webhook returned structured nodes to insert
        if isinstance(results, dict) and "data" in results:
            data = results["data"]
            if isinstance(data, list):
                results = data
                
        if isinstance(results, list):
            for res in results:
                if isinstance(res, dict) and "nodes" in res:
                    for node_dict in res["nodes"]:
                        node_type = node_dict.get("_type")
                        if node_type:
                            cls = get_type(node_type)
                            if cls:
                                kwargs = {k: v for k, v in node_dict.items() if k != "_type"}
                                try:
                                    node_obj = cls(**kwargs)
                                    self.create_node(node_obj)
                                    if original_input and len(original_input) > 0:
                                        self.create_relationship(original_input[0], node_obj, "HAS_RESULT")
                                except Exception as e:
                                    Logger.warn(self.sketch_id, {"message": f"Failed to create {node_type} node: {e}"})
                                    
        return results"""

content = re.sub(
    r"    def postprocess\(self, results: List\[OutputType\], original_input: List\[InputType\]\) -> List\[OutputType\]:.*return results",
    new_postprocess,
    content,
    flags=re.DOTALL
)

with open('flowsint-enrichers/src/flowsint_enrichers/n8n/connector.py', 'w') as f:
    f.write(content)
