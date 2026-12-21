# Find the real line range of a method body, so delay injection starts at the first statement.
#
# LineRange from collect_method_body.py is the tree-sitter method node: it starts at the first
# annotation/modifier line and ends at the closing brace. The wrapper used range(start_line + 2, end_line),
# which assumes exactly one annotation line. With no annotation it skips the first body line; with a
# multi-line signature or several annotations it lands inside the signature.
#
# get_method_body_lines() re-parses the file and returns the first statement line and the closing-brace line.

from functools import lru_cache


def _make_java_parser():  # works with the old tree_sitter_languages API and the new tree_sitter_java one
    try:
        from tree_sitter import Parser
        from tree_sitter_languages import get_language
        parser = Parser()
        parser.set_language(get_language("java"))
        return parser
    except ImportError:
        import tree_sitter_java
        from tree_sitter import Language, Parser
        return Parser(Language(tree_sitter_java.language()))


_PARSER = _make_java_parser()
_METHOD_TYPES = ("method_declaration", "constructor_declaration")
_COMMENT_TYPES = ("line_comment", "block_comment")


@lru_cache(maxsize=64)
def _parse(java_file_path):
    with open(java_file_path, "rb") as f:
        return _PARSER.parse(f.read())


def _all_methods(node):
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type in _METHOD_TYPES:
            yield n
        stack.extend(n.children)


def _find_method_node(tree, start_line, end_line):
    """Method node whose range is exactly start_line-end_line (1-based); else the smallest one that contains it."""
    exact, containing = [], []
    for m in _all_methods(tree.root_node):
        s, e = m.start_point[0] + 1, m.end_point[0] + 1
        if s == start_line and e == end_line:
            exact.append(m)
        elif s <= start_line and end_line <= e:
            containing.append(m)
    if exact:
        return exact[0]
    if containing:
        return min(containing, key=lambda m: m.end_byte - m.start_byte)
    return None


def get_method_body_lines(java_file_path, start_line, end_line):
    """
    Return (first_body_line, closing_brace_line), both 1-based, for the method at LineRange start_line-end_line.
    Delays then go before every line in range(first_body_line, closing_brace_line).
    Return None when there is no line where a sleep can be inserted safely:
    abstract/interface method, empty body, or a body written on the same line as its opening brace.
    """
    tree = _parse(str(java_file_path))
    method = _find_method_node(tree, start_line, end_line)
    if method is None:
        print(f"no method node at {java_file_path}:{start_line}-{end_line}")
        return None

    body = method.child_by_field_name("body")
    if body is None:  # abstract or interface method
        return None

    statements = [c for c in body.named_children if c.type not in _COMMENT_TYPES]
    # A constructor's super(...)/this(...) must stay the first statement, so start after it.
    if statements and statements[0].type == "explicit_constructor_invocation":
        statements = statements[1:]
    if not statements:
        return None

    first_body_line = statements[0].start_point[0] + 1
    open_brace_line = body.start_point[0] + 1
    closing_brace_line = body.end_point[0] + 1
    if first_body_line == open_brace_line:  # e.g. "int get() { return x; }": a sleep before this line breaks the code
        print(f"body starts on the brace line at {java_file_path}:{first_body_line}, skipping")
        return None
    return first_body_line, closing_brace_line
