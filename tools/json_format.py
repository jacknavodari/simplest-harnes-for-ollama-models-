@tool(
    name="json_format",
    description="Prettify or validate JSON. Returns formatted JSON or validation error.",
    params={
        "text": {"type": "string", "description": "JSON string to format/validate"},
        "indent": {"type": "integer", "description": "Indentation spaces (default 2)"}
    },
    required=["text"]
)
def tool_json_format(args):
    import json
    text = args["text"]
    indent = int(args.get("indent", 2))
    try:
        obj = json.loads(text)
        return json.dumps(obj, indent=indent, ensure_ascii=False)
    except json.JSONDecodeError as e:
        return f"Invalid JSON: {e}"
