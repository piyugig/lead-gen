"""Feature modules.

Every capability of the product is a self-contained package here:

    modules/system/     -- health and diagnostics                (Step 1)
    modules/scraping/   -- providers, parsing, enrichment, jobs  (Steps 3-5)
    modules/campaigns/  -- email campaigns                       (future)
    modules/whatsapp/   -- WhatsApp outreach                     (future)
    modules/crm/        -- pipeline and activity tracking        (future)

A module may depend on `app.core` and `app.domain`. It must never import
another module's internals; cross-module communication goes through the domain
layer, and later through the event bus. That rule is what stops module number
six from turning this codebase into a knot.
"""
