import csv
import sys
from pathlib import Path
from tree_sitter import Parser
from tree_sitter_languages import get_language
import re

# Parse input arguments
#main_module, test_name, slug, *modules = sys.argv[1:]

main_module = sys.argv[1]
test_name = sys.argv[2]
slug = sys.argv[3]
modules = sys.argv[4:]

module_with_underscore = "_".join([m.replace("/", "_") for m in modules])
main_module_with_underscore = main_module.replace("/", "_")
slug = slug.replace("/", "_")

# Set up Tree-sitter Java parser
JAVA_LANGUAGE = get_language("java")
parser = Parser()
parser.set_language(JAVA_LANGUAGE)

# Load executed methods from CSV
executed_methods_file = f"{slug}_{main_module_with_underscore}_{test_name}_executed_methods.csv"
executed_methods = set()
class_to_methods = {}
coverage_map = {}
# Line and source file of each executed method, taken from JaCoCo's coverage.xml
first_line_map = {}
source_file_map = {}

with open(executed_methods_file, newline='') as f:
    reader = csv.DictReader(f)
    for row in reader:
        full_class_name = row["Class"]
        method_name = row["Method"]
        descriptor_name = row["Descriptor"]
        key = (full_class_name, method_name, descriptor_name)
        executed_methods.add(key)
        class_to_methods.setdefault(full_class_name, set()).add((method_name, descriptor_name))
        # Store coverage info
        coverage_map[key] = (
            row.get("Lines Covered", ""),
            row.get("Total Lines", ""),
            row.get("Coverage %", "")
        )
        line = (row.get("First Line") or "").strip()
        if line.isdigit():
            first_line_map[key] = int(line)
        if row.get("Source File"):
            source_file_map[full_class_name] = row["Source File"]

# Container for extracted methods
extracted = []
seen = set()


def all_method_nodes(root):
    """Every method and constructor node in the file, nested ones included."""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in ("method_declaration", "constructor_declaration"):
            yield node
        stack.extend(node.children)


def source_method_name(node, code):
    if node.type == "constructor_declaration":
        return "<init>"
    name_node = node.child_by_field_name("name")
    return code[name_node.start_byte:name_node.end_byte].decode() if name_node else None


def add_extracted(key, node, code):
    start_line, _ = node.start_point
    end_line, _ = node.end_point
    rng = f"{start_line + 1}-{end_line + 1}"
    body = code[node.start_byte:node.end_byte].decode()
    lines_covered, total_lines, coverage_pct = coverage_map.get(key, ("", "", ""))
    extracted.append((
        key[0],
        key[1],
        key[2],
        lines_covered,
        total_lines,
        coverage_pct,
        body,
        rng
    ))


def enclosing_class_name(node, code):
    parent = node.parent
    while parent is not None:
        if parent.type in ("class_declaration", "enum_declaration", "record_declaration"):
            name_node = parent.child_by_field_name("name")
            return code[name_node.start_byte:name_node.end_byte].decode() if name_node else None
        if parent.type == "object_creation_expression":  # anonymous class
            return None
        parent = parent.parent
    return None


def descriptor_param_count(descriptor):
    params = descriptor[1:descriptor.index(")")]
    return len(re.findall(r"\[*(?:[BCDFIJSZ]|L[^;]+;)", params))


def find_constructor(nodes, code, class_name, descriptor):
    """Explicit constructor of a named class (Outer$Inner -> Inner); None for anonymous classes."""
    simple_name = re.sub(r"^\d+", "", class_name.split(".")[-1].split("$")[-1])  # 1ThrottleFunction -> ThrottleFunction
    if not simple_name:
        return None
    ctors = [n for name, n in nodes if name == "<init>" and enclosing_class_name(n, code) == simple_name]
    if len(ctors) <= 1:
        return ctors[0] if ctors else None
    # Overloaded constructors: match the parameter count (an inner class gets the outer instance as an extra one)
    count = descriptor_param_count(descriptor)
    for n in ctors:
        params = n.child_by_field_name("parameters")
        n_params = len(params.named_children) if params else 0
        if n_params == count or n_params == count - 1:
            return n
    return ctors[0]


def extract_methods(code: bytes, class_name: str):
    """
    Find the source of every executed method of class_name (a bytecode name such as Flowables$4).

    Anonymous classes ($4) and local classes ($1ThrottleFunction) have no such name in the source,
    so a method is found by its line instead of its class name: JaCoCo gives the first line of the
    method's bytecode (e.g. 306), and the method is the smallest method node with the same name whose
    range contains that line. That also separates overloads, since each has its own line.
    """
    tree = parser.parse(code)
    nodes = [(source_method_name(n, code), n) for n in all_method_nodes(tree.root_node)]

    for method_name, descriptor in sorted(class_to_methods.get(class_name, set())):
        key = (class_name, method_name, descriptor)
        if key not in executed_methods or key in seen:
            continue
        seen.add(key)  # also when nothing is found, so a second module with the same file does not warn again
        line = first_line_map.get(key)

        if line is None:
            # No line in the CSV (old CSV, or class compiled without debug info): first method with this name
            for name, node in sorted(nodes, key=lambda x: x[1].start_byte):
                if name == method_name:
                    print(f"[WARN] No line for {class_name}.{method_name}{descriptor}, "
                          f"took the first '{method_name}' at line {node.start_point[0] + 1}", file=sys.stderr)
                    add_extracted(key, node, code)
                    break
            continue

        containing = [node for name, node in nodes
                      if name == method_name and node.start_point[0] + 1 <= line <= node.end_point[0] + 1]
        if not containing and method_name == "<init>":
            # A constructor's first line can be a field initializer above it (private int x = 0;)
            ctor = find_constructor(nodes, code, class_name, descriptor)
            if ctor is not None:
                containing = [ctor]
        if not containing:
            # Bytecode with no source method of its own: lambda bodies (lambda$x$0), anonymous-class
            # constructors, compiler-generated bridge methods.
            print(f"[WARN] No source method '{method_name}' contains line {line} for "
                  f"{class_name}.{method_name}{descriptor}", file=sys.stderr)
            continue
        # Smallest one, so a method inside an anonymous class wins over an outer method with the same name
        node = min(containing, key=lambda n: n.end_byte - n.start_byte)
        add_extracted(key, node, code)


def source_rel_path(class_name):
    """Flowables$4 -> com/github/davidmoten/rx2/Flowables.java (uses JaCoCo's source file name when known)."""
    package_dir = "/".join(class_name.split(".")[:-1])
    source_file = source_file_map.get(class_name)
    if source_file:
        return f"{package_dir}/{source_file}" if package_dir else source_file
    return class_name.replace(".", "/").split("$")[0] + ".java"


# Search source files for each executed method
for class_name in class_to_methods:
    rel_path = source_rel_path(class_name)
    found = False
    for module in modules + [main_module]:

        if slug == "zxing_zxing":
            candidate_roots = [Path(module) / "src"]
        else:
            candidate_roots = [Path(module) / "src/main/java"]

        for src_root in candidate_roots:
            #src_root = Path(module) / "src/main/java"
            full_path = src_root / rel_path
            if full_path.exists():
                with open(full_path, "rb") as f:
                    code = f.read()
                extract_methods(code, class_name)
                found = True
                break
    if not found:
        #print(f"[WARN] Source not found for: {class_name}")
        print(f"[WARN] Source not found for: {class_name}", file=sys.stderr)

# Save extracted methods
output_csv = f"{slug}_{main_module_with_underscore}_{test_name}_executed_method_bodies.csv"
with open(output_csv, "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["Class", "Method", "Descriptor", "Lines Covered", "Total Lines", "Coverage %", "Body", "LineRange"])
    writer.writerows(extracted)

# 1) Number of executed methods we actually extracted
executed_methods_count = len(extracted)

# 2) Total token count across all extracted method bodies
total_token_count = sum(
    len(re.findall(r"\w+", body))
        for (_, _, _, _, _, _, body, _) in extracted
            )

print(f"executed_methods_count={executed_methods_count}:total_token_count={total_token_count}")
