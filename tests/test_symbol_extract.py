from tracedesk.method_context import definitions, enclosing_names, method_names


def test_numeric_entities_in_mixed_language_queries_only():
    query = "新&#x42;uilder&#40;x&#41;、&#97;ddEntry、s&#X65;tValue()"
    assert method_names(query) == ["Builder", "addEntry", "setValue"]
    body = 'void addEntry() { log("&#x7d;"); }'
    assert definitions(body, ["addEntry"]) == {"addEntry": [body]}


def test_package_private_constructors_annotations_overloads_and_nested_classes():
    first = "Cache() { this(1); }"
    second = '@Deprecated(since = "2")\n    Cache(int n) throws Exception { count = n; }'
    third = "public Cache(long n) { this((int) n); }"
    source = f"""
    class Cache<T> extends Base<T> {{
        {first}
        {second}
        {third}
        static class Entry {{ Entry(T data) {{}} }}
    }}
    """
    assert definitions(source, ["Cache", "Entry"]) == {
        "Cache": [first, second, third],
        "Entry": ["Entry(T data) {}"],
    }


def test_do_not_count_calls_anonymous_classes_comments_or_strings_as_constructors():
    source = """
    // class Widget { Widget() {} }
    class Widget {
        String label = "Widget() {}";
        /* Widget() {} */
        Widget holder = new Widget() { };
        void make() {
            new Widget();
            if (loadWidget()) { launch(); }
            new <String> Widget("str") {};
            new @Special Widget() {};
            return new Widget(1) { };
        }
    }
    record Job(String id) {}
    """
    assert definitions(source, ["Widget", "loadWidget", "Job"]) == {}
    assert enclosing_names(source, 6) == []
    assert enclosing_names(source, 9) == ["make"]


def test_line_inside_multiline_declaration_or_body():
    source = "\r\n".join(
        [
            "class Box {",
            '    @SuppressWarnings("unused")',
            "    Box(",
            "        String data) {",
            "        // }",
            "    }",
            "    int field;",
            "    int count() { return 1; } void reset() {}",
            "}",
        ]
    )
    for line in (2, 3, 4, 5, 6):
        assert enclosing_names(source, line) == ["Box"]
    for line in (0, 1, 7, 9, 10):
        assert enclosing_names(source, line) == []
    assert enclosing_names(source, 8) == ["count", "reset"]
