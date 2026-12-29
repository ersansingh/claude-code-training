plugins {
    id("monorepo.python-qe")
}

// The evaluation package sits next to tests/ and is linted with them (mypy follows the imports).
listOf("ruffCheck", "ruffFormatCheck").forEach { name ->
    tasks.named<Exec>(name) { args("qe/ab-testing/merchandising-assistant/ma_eval") }
}
