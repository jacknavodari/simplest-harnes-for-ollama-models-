@tool(
    name="uuid_gen",
    description="Generate one or more UUIDs (v4).",
    params={
        "count": {"type": "integer", "description": "Number of UUIDs to generate (default 1, max 20)"}
    },
    required=[]
)
def tool_uuid_gen(args):
    import uuid
    count = min(max(int(args.get("count", 1)), 1), 20)
    return "\n".join(str(uuid.uuid4()) for _ in range(count))
