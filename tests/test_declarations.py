import pytest

from tracedesk.declarations import code_only, declarations
from tracedesk.method_context import definitions


def blocks(path, source):
    result = []
    for decl in declarations(path, source):
        assert 0 <= decl.start <= decl.name_start < decl.end <= len(source)
        assert source.startswith(decl.name, decl.name_start)
        result.append((decl.name, source[decl.start : decl.end]))
    return result


def test_java_overloaded_methods_and_constructors_with_interface_and_abstract_signatures():
    api = "@Limit(values = {1, 2})\n    <T> List<T> read(@Valid T value) throws IOException;"
    abstract = "protected abstract int read(int count);"
    ctor = "Reader(int id) { this.id = id; }"
    method = """@Override
    public <T extends Comparable<T>>
    Map<T, List<T>> read(
        T key,
        @Valid List<T> items
    ) throws IOException {
        return Map.of(key, items);
    }"""
    source = f"""interface Readable {{
    {api}
}}
abstract class Reader implements Readable {{
    private int id;
    {ctor}
    {abstract}
    {method}
}}"""
    assert blocks("Reader.java", source) == [
        ("read", api),
        ("Reader", ctor),
        ("read", abstract),
        ("read", method),
    ]
    assert definitions(source, ["read"]) == {"read": [method]}


def test_java_calls_and_initializers_are_not_declarations():
    body = """void run() {
        if (ready()) { execute(1); }
        this.other.run();
        Runnable r = () -> execute(3);
        new Worker() {};
    }"""
    source = f"""class Task {{
        private static final Task INSTANCE = new Task();
        int count = load();
        String example = "void wrong() {{}}";
        static {{ warmup(); }}
        {body}
        // void broken() {{}}
        void incomplete() {{
    """
    assert blocks("Task.java", source) == [("run", body)]


def test_generic_fluent_calls_and_same_class_references_are_not_overloads():
    first = """@RequestMapping(value = {"/root", "/other"})
    public void save() {
        this.save(1);
        // builder.save() }{
        builder.<String>save("}");
    }"""
    second = "void save(int count) { /* } */ builder.save(count); }"
    source = f"""class Cart {{
    private final Object state = builder.<String>save();
    {first}
    {second}
}}"""
    assert blocks("Cart.java", source) == [("save", first), ("save", second)]
    changed = source.replace("this.save(1)", "this.save(2)")
    assert blocks("Cart.java", changed) == [
        ("save", first.replace("this.save(1)", "this.save(2)")),
        ("save", second),
    ]


@pytest.mark.parametrize(
    "path,source",
    [
        ("Example.java", 'find("藏起來 hidden()"); // hidden()\r\n/* hidden()\n */ next();'),
        ("example.ts", "find(\x60hidden()\x60); // hidden()\r\nnext();"),
        ("example.kt", 'find("""hidden()\n"""); next();'),
        ("example.vue", "<!-- hidden() -->\n<script>find('hidden()'); next()</script>"),
        ("example.py", "find('''hidden()\n''')  # hidden()\r\nnext()"),
    ],
)
def test_mask_preserves_original_offsets_and_lines(path, source):
    code = code_only(path, source)
    assert "hidden" not in code
    assert len(source) == len(code)
    assert code.index("find") == source.index("find")
    assert code.index("next") == source.index("next")
    assert [(i, c) for i, c in enumerate(source) if c in "\r\n"] == [
        (i, c) for i, c in enumerate(code) if c in "\r\n"
    ]


@pytest.mark.parametrize(
    "path,source",
    [
        ("Item.java", 'class Item { String pick() { return "}"; } }'),
        ("item.js", 'const pick = () => "ok";'),
        ("item.kt", 'fun pick() = "ok"'),
        ("item.py", 'def pick(): return "ok"'),
    ],
)
def test_reuse_code_mask(path, source, monkeypatch):
    code = code_only(path, source)
    expected = list(declarations(path, source))
    assert len(expected) == 1
    monkeypatch.setattr("tracedesk.declarations.code_only", None)
    assert list(declarations(path, source, masked=code)) == expected


def test_python_ast_offsets_use_characters_not_utf8_bytes():
    method = '@log("資料")\r\n    async def 儲存(self, text):\r\n        return "中文"'
    source = "class Repository:\r\n    " + method + "\r\n    # def ignored(): pass\r\n"
    assert blocks("repo.py", source) == [("儲存", method)]
    assert blocks("broken.py", "def f(:") == []


@pytest.mark.parametrize(
    "path,name,method",
    [
        ("api.ts", "load", "export async function load<T>(x: T): Promise<T> { return x; }"),
        ("app.js", "run", "const run = async (x) => { if (x) { act(x); } }"),
        ("math.ts", "scale", "const scale = (v: number): number => Math.max(v, 2)"),
        ("app.js", "double", "const double = x => x * 2"),
        ("utils.kt", "find", "private suspend fun find(id: Int): Data { return fetch(id) }"),
        ("utils.kt", "compute", "fun compute(v: Int) = calc(v, 1)"),
    ],
)
def test_script_declarations_and_calls(path, name, method):
    source = f"// init()\n{method};\nif (ready()) {{ run(); }}\nclient.find(1);"
    assert blocks(path, source) == [(name, method)]


def test_vue_object_and_typescript_class_methods():
    method = "async save(item) { await submit(item); }"
    assert blocks("app.vue", "<script>export default { methods: { " + method + " } }</script>") == [
        ("save", method)
    ]
    method = "private fetch(id: number): string { return get(id); }"
    assert blocks("app.ts", "class Data { " + method + " }") == [("fetch", method)]


def test_long_non_declarations():
    assert not blocks("app.ts", "load()" + " " * 100_000 + ";")
    assert not blocks("app.java", "class Data { " + "z" * 100_000 + " = call(); }")


@pytest.mark.parametrize(
    "path,source",
    [
        ("sales.py", "total = rf\"金額 {{ignore(1)}} {price(q):>{width()}} {cost('ignore(2)')}\""),
        ("sales.py", 'total = f"""中文\r\n{price(q)} {cost("ignore(2)")}""" # ignore(3)'),
        ("sales.js", 'let total = \x60\\${ignore(1)} ${price(q)} ${cost("ignore(2)")}\x60;'),
        ("sales.ts", "const total = \x60金額 ${price(q)}\r\n${cost(/* ignore(1) */q)}\x60;"),
        ("sales.kt", 'val total = "\\${ignore(1)} ${price(q)} ${cost(q)}"'),
        ("sales.kt", 'val total = """${price(q)}\r\nignore(1) ${cost(q)}"""'),
        (
            "sales.vue",
            """<template>
            <!-- <span :title="ignore(1)">{{ ignore(2) }}</span> -->
            <span v-if="enabled()" @click.stop="price(q)" title="ignore(3)"
                :label="cost('ignore(4)')">{{ total() }} ignore(5)</span>
        </template>
        <script setup>function sum() { return calc() }</script>
        <style>p { content: "ignore(6)" }</style>""",
        ),
    ],
)
def test_embedded_expressions_retain_original_call_offsets(path, source):
    code = code_only(path, source)
    assert len(code) == len(source)
    assert "ignore" not in code
    for target in ("price(q)", "cost(", "total()", "width()", "enabled()", "calc()"):
        if target in source:
            assert code.index(target) == source.index(target)
    for i, ch in enumerate(source):
        if ch in "\r\n":
            assert code[i] == ch


@pytest.mark.parametrize(
    "path,source",
    [
        ("sales.py", 'total = "plain {cost(q)}"'),
        ("sales.js", "var total = '${cost(q)}'"),
        ("sales.kt", 'val total = "\\${cost(q)}"'),
        ("sales.vue", '<p class="test" title="cost(q)">cost(q)</p>'),
        ("sales.java", 'String total = "${cost(q)}";'),
    ],
)
def test_literal_template_text_stays_masked(path, source):
    assert "cost" not in code_only(path, source)
