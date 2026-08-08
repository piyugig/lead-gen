"""The scraping module: providers, parsing, enrichment and job execution.

Step 2 added `deduplicator.fingerprint_for`, the fingerprint strategy. Step 3
adds the framework-free scraping core: `registry.ScraperRegistry` (provider
lookup) and `lead_builder.build_lead` (`RawBusiness` -> `Lead`). The concrete
providers, the browser adapter and the job runner follow in the rest of Steps
3-5.
"""
