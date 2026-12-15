from tracedesk.method_context import definitions, method_names


def test_first_review_shows_unchanged_helpers_and_same_name_in_another_class():
    from tracedesk.files import Snapshot
    from tracedesk.knowledge import review_prompt

    service = "public boolean verifyToken() { return true; }"
    resource = "public void verifyToken() { callService(); }"
    old = Snapshot({"Service.java": "class Service {\n" + service + "\n}"})
    new = Snapshot(
        {
            "Service.java": "class Service {\n" + "// padding\n" * 5000 + service + "\n}",
            "Resource.java": "class Resource {\n" + resource + "\n}",
        }
    )
    prompt = review_prompt("寫法審查", "", "", "+verifyToken();", list(new.files), old, new)
    assert service in prompt and resource in prompt
    assert "Service.java · verifyToken（與比較基準逐字相同）" in prompt
    assert "Resource.java · verifyToken（待審查版本）" in prompt


def test_summary_uses_original_part_not_all_changed_paths(monkeypatch):
    from tracedesk import knowledge
    from tracedesk.files import Snapshot
    from tracedesk.review_evidence import batch_paths, referenced

    monkeypatch.setattr(knowledge, "LIMIT", 480)
    new = Snapshot({"a.py": "a" * 180, "b.py": "b" * 180})
    assert batch_paths({"part": 2}, Snapshot(), new) == ["b.py"]
    assert batch_paths({"part": 2, "paths": ["a.py"]}, Snapshot(), new) == ["a.py"]
    names = ["application.yml", "src/Utils.java"]
    assert list(referenced(names, "application/x-www-form-urlencoded 用 Utils 處理")) == [
        "src/Utils.java"
    ]
    assert list(referenced(names, "請核對 application.yml")) == ["application.yml"]


def test_mixed_language_and_content_type():
    text = (
        "新舊流程共用buildSingleOrderData，沿用 verifyOrderService、validateOrderServiceToken "
        "及 encodeFormParameters，application/x-www-form-urlencoded。"
        "再調用 encodeFormParameters() 以及 encode (params)；if (success) return (x)。"
    )
    assert method_names(text) == [
        "buildSingleOrderData",
        "verifyOrderService",
        "validateOrderServiceToken",
        "encodeFormParameters",
        "encode",
    ]
    assert not method_names("application/x-www-form-urlencoded HTTP 200 UTF-8")


def test_java_definition_preserves_original_source():
    body = r'''@Override
    public static <T> Map<String, T>
    encodeFormParameters(
        @NotNull(message = "bad )") T data
    ) throws IOException,
        IllegalArgumentException
    {
        // } This is not the end.
        String json = "{\"key\": \"}\"}";
        String block = """
            } } } {
            """;
        char close = '}';
        /* } */ if (data != null) { return encode(data); }
        return null;
    }'''
    code = (
        "class Example { void caller() { encodeFormParameters(x); }\n"
        + "  int field = 1;\n" * 2000
        + "    "
        + body
        + "\n    void nextMethod() {} }"
    )
    assert definitions(code, ["encodeFormParameters", "encode"]) == {"encodeFormParameters": [body]}


def test_reject_non_definitions_and_keep_overloads():
    code = """
        // public String parseItem(int a) {}
        String mock = "public String parseItem(int a) {}";
        /* public String parseItem(int a) {} */
        abstract String parseItem(long a);
        void caller() {
            if (parseItem(0)) {}
            var foo = new parseItem(0) {};
            helper.parseItem(0);
        }
        int parseItem() {return 1;} int parseItem(int x) {return x;}
        int parseItem(boolean a) { return 2;
    """
    assert definitions(code, ["parseItem", "absent"]) == {
        "parseItem": ["int parseItem() {return 1;}", "int parseItem(int x) {return x;}"]
    }
