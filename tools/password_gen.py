@tool(
    name="password_gen",
    description="Generate a random password.",
    params={
        "length": {"type": "integer", "description": "Password length (default 16, min 4, max 128)"},
        "count": {"type": "integer", "description": "Number of passwords (default 1, max 10)"}
    },
    required=[]
)
def tool_password_gen(args):
    import secrets
    import string
    length = min(max(int(args.get("length", 16)), 4), 128)
    count = min(max(int(args.get("count", 1)), 1), 10)
    chars = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    passwords = []
    for _ in range(count):
        pw = "".join(secrets.choice(chars) for _ in range(length))
        passwords.append(pw)
    return "\n".join(passwords)
