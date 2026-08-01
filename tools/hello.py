@tool(
    name="hello",
    description="Say hello to someone by name.",
    params={
        "name": {"type": "string", "description": "Name to greet"}
    },
    required=["name"]
)
def tool_hello(args):
    return f"Hello, {args['name']}! Nice to meet you."