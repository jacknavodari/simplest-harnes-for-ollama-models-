import os
import shutil
import subprocess


def _exe():
    return (os.environ.get("BOOK_TO_SKILL_EXE")
            or shutil.which("book-to-skill")
            or shutil.which("book-to-skill.exe"))


@tool(
    name="book_to_skill",
    description="Convert a book, PDF, EPUB, DOCX, or folder of documents into an agent skill. Creates structured chapter files, glossary, patterns, and cheatsheet for on-demand reference.",
    params={
        "path": {"type": "string", "description": "Path to the book file or folder (PDF, EPUB, DOCX, MD, HTML, RTF, MOBI)"},
        "mode": {"type": "string", "description": "Extraction mode: 'text' (fast, default) or 'technical' (tables, code, formulas)"}
    },
    required=["path"]
)
def tool_book_to_skill(args):
    input_path = args.get("path", "").strip()
    mode = args.get("mode", "text").strip()

    if not input_path:
        return "Error: no path provided."

    if not os.path.exists(input_path):
        return f"Error: path not found: {input_path}"

    if mode not in ("text", "technical"):
        mode = "text"

    try:
        result = subprocess.run(
            [_exe() or "book-to-skill", input_path, "--mode", mode],
            capture_output=True,
            text=True,
            timeout=300
        )
        output = result.stdout.strip()
        errors = result.stderr.strip()

        if result.returncode != 0:
            return f"book-to-skill failed:\n{errors or output}"

        return output or "Done — skill created."
    except FileNotFoundError:
        return ("Error: book-to-skill not found on PATH. Install it "
                "(pip install book-to-skill) or set BOOK_TO_SKILL_EXE.")
    except subprocess.TimeoutExpired:
        return "Error: conversion timed out (5 min limit). File may be too large."
    except Exception as e:
        return f"Error: {e}"


@tool(
    name="book_to_skill_check",
    description="Check which book-to-skill extractors are installed and ready (PDF, EPUB, DOCX, etc).",
    params={},
    required=[]
)
def tool_book_to_skill_check(args):
    try:
        result = subprocess.run(
            [_exe() or "book-to-skill", "--check"],
            capture_output=True,
            text=True,
            timeout=30
        )
        return result.stdout.strip() or result.stderr.strip()
    except FileNotFoundError:
        return "Error: book-to-skill not found on PATH (pip install book-to-skill)."
    except Exception as e:
        return f"Error: {e}"
