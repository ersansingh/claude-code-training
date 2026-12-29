plugins {
    id("monorepo.python-qe")
}

// The helper package sits next to tests/ and is linted with them (mypy follows the imports).
listOf("ruffCheck", "ruffFormatCheck").forEach { name ->
    tasks.named<Exec>(name) { args("qe/itest/discharge-summary-service/ds_itest") }
}
