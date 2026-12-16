from tracedesk.files import Snapshot
from tracedesk.implementation_context import implementation_context


def example():
    return {
        "api/Endpoint.java": """
            import app.Forms.Order;
            class Endpoint {
              private final Manager manager;
              void submit(@Valid Order order) { manager.process(order); }
              void cancel() { manager.remove(); }
            }""",
        "app/Forms.java": """
            class Forms {
              static class Other { int unrelated; }
              public static class Order {
                @NotBlank(message = "missing }")
                private String number;
                @Size(groups = {New.class, Old.class}, min = 2) String status;
                static final String INTERNAL = "internal";
                void neverCalled() { }
              }
            }""",
        "app/Manager.java": """
            class Manager {
              private final Store store;
              void process(Order order) {
                // store.remove();
                store.write(order);
                check(order);
              }
              boolean check(Order order) { return order.number != null; }
              void remove() { store.remove(); }
            }""",
        "app/Store.java": """
            class Store {
              void write(Order item) { archive(item); }
              void archive(Order item) { }
              void remove() { }
            }""",
        "other/Forms2.java": "class Forms2 { static class Order { int wrong; } }",
        "other/Noise.java": 'class Noise { String text = "class Order { }"; void process() { } }',
    }


def lookup(files, query="檢查 submit() 是否接受空白欄位", budget=18000):
    return implementation_context(Snapshot(files), ["api/Endpoint.java"], query, budget)


def test_nested_input_validation_and_two_levels_of_calls():
    text, hits = lookup(example())
    assert hits == ["app/Forms.java", "app/Manager.java", "app/Store.java"]
    assert "public static class Order {" in text
    assert '@NotBlank(message = "missing }")\n                private String number;' in text
    assert "@Size(groups = {New.class, Old.class}, min = 2) String status;" in text
    assert "void process(Order order)" in text
    assert "boolean check(Order order) { return order.number != null; }" in text
    assert "void write(Order item) { archive(item); }" in text
    for other in [
        "void archive(",
        "void remove(",
        "void neverCalled",
        "unrelated",
        "wrong",
        "INTERNAL",
    ]:
        assert other not in text
    for path in hits:
        assert path in text


def test_snapshot_only_and_no_guessing_for_duplicate_types_or_overloads():
    files = example()
    files["api/Endpoint.java"] = files["api/Endpoint.java"].replace("import app.Forms.Order;", "")
    files["app/Manager.java"] = "class Manager { void process(Order item) {} void process() {} }"
    assert lookup(files) == ("", [])
    del files["other/Forms2.java"]
    del files["app/Manager.java"]
    text, hits = lookup(files)
    assert hits == ["app/Forms.java"]
    assert "number" in text
    assert "process" not in text


def test_short_budget_reserves_space_and_reports_only_shown_paths():
    files = example()
    files["app/Forms.java"] = files["app/Forms.java"].replace(
        "static final", "String optional;\n" * 300 + "static final"
    )
    for budget in (0, 60, 180, 850, 1500):
        text, hits = lookup(files, budget=budget)
        assert len(text) <= budget
        assert set(hits) == {path for path in files if path in text}
    assert "@NotBlank" in text and "void process(" in text and "void write(" in text


def test_record_and_static_method_calls_are_anchored_in_source():
    files = {
        "api/Endpoint.java": """
            class Endpoint {
              void create(Envelope.Form data) {
                Validate.accept(data);
                String hint = "Secret.inspect()";
              }
              void reload() { Secret.inspect(); }
            }""",
        "Validate.java": "class Validate { static boolean accept(Form data) { return true; } }",
        "Envelope.java": "class Envelope { record Form(@NotNull String key) {} }",
        "Secret.java": "class Secret { static void inspect() { } }",
        "Secret.txt": "class Form { String key; }",
    }
    text, hits = lookup(files, "核對 create()")
    assert hits == ["Envelope.java", "Validate.java"]
    assert "record Form(@NotNull String key)" in text
    assert "static boolean accept(Form data) { return true; }" in text
    assert lookup(files, "核對不存在的類型") == ("", [])


def test_no_external_receiver_fallback_or_recursive_loop():
    files = {
        "api/Endpoint.java": """
            class Endpoint {
              void submit() { unknown.accept(); again(); }
              void again() { again(); }
            }""",
        "Other.java": "class Other { boolean accept() { return false; } }",
    }
    text, hits = lookup(files)
    assert hits == ["api/Endpoint.java"]
    assert text.count("void again()") == 1 and "accept" not in text


def test_tight_budget_favors_input_constraints_and_calls_over_getters_and_locals():
    files = example()
    files["api/Endpoint.java"] = """
        import app.Forms.Order;
        class Endpoint {
          Manager manager;
          void submit(@Valid Order order) {
            Configuration settings = getSettings();
            order.getNumber();
            this.manager.process(order);
          }
        }"""
    files["app/Forms.java"] = (
        files["app/Forms.java"]
        .replace("@NotBlank", "String unused;\n" * 300 + "@NotBlank")
        .replace("void neverCalled() { }", "String getNumber() { return number; }")
    )
    files["Configuration.java"] = "class Configuration {" + "String option;" * 1500 + "}"
    text, hits = lookup(files, "submit() 入口參數 Order、Configuration、getNumber、process", 1000)
    assert "@NotBlank" in text
    assert "void process(" in text and "void write(" in text
    assert "Configuration.java" not in hits


def test_uniquely_matching_concrete_implementation_only():
    files = {
        "api/Endpoint.java": "class Endpoint { Gateway server; void submit(){ server.send(); } }",
        "Gateway.java": "interface Gateway { void send(); }",
        "Service.java": "class Service implements Gateway { public void send() { doWork(); } }",
        "Another.java": "class Another { public void send() { wrong(); } }",
    }
    text, hits = lookup(files)
    assert "Service.java" in hits and "public void send() { doWork(); }" in text
    files["Another.java"] = "class Another implements Gateway { public void send() { wrong(); } }"
    assert lookup(files) == ("", [])


def test_qualified_name_does_not_substitute_a_different_outer_or_package():
    files = {
        "api/Endpoint.java": """
            import trial.Inputs.Order;
            class Endpoint { void submit(Order data) {} }
        """,
        "Other.java": "class Other { static class Order { String number; } }",
        "demo/Inputs.java": "package demo; class Inputs { static class Order { String number; } }",
    }
    assert lookup(files) == ("", [])
