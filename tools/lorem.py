@tool(
    name="lorem",
    description="Generate Lorem Ipsum placeholder text.",
    params={
        "paragraphs": {"type": "integer", "description": "Number of paragraphs (default 3, max 20)"},
        "words_per": {"type": "integer", "description": "Approx words per paragraph (default 50)"}
    },
    required=[]
)
def tool_lorem(args):
    import random
    LOREM = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna aliqua ut enim ad minim veniam quis nostrud exercitation ullamco laboris nisi ut aliquip ex ea commodo consequat duis aute irure dolor in reprehenderit in voluptate velit esse cillum dolore eu fugiat nulla pariatur excepteur sint occaecat cupidatat non proident sunt in culpa qui officia deserunt mollit anim id est laborum".split()
    paras = min(max(int(args.get("paragraphs", 3)), 1), 20)
    wps = max(int(args.get("words_per", 50)), 10)
    result = []
    for _ in range(paras):
        words = [random.choice(LOREM) for _ in range(wps)]
        words[0] = words[0].capitalize()
        result.append(" ".join(words) + ".")
    return "\n\n".join(result)
