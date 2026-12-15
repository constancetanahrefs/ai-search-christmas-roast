"""P3 tagging vocabulary (v6, 15 Dec): short fixed lists per question type + the old->new q1 mapping.

q1 categories: 31 broad groups (was 188 free-form tags; the old tags live in table ass_tag_map).
q3/q4/q5/q6: finer fixed lists than v5 (v5 lists were too coarse: 'features/capabilities' / 'consumers' / 'one-off purchase' absorbed almost everything).
Tags are cached per (domain, question, value hash) in ass_tag_cache; the cache key carries TAG_VERSION for q3-q6, so changing a list means bumping the version.
"""
TAG_VERSION = "v6"

# Broad business categories used to tag "what it does" answers (P3 Q1). The original install also kept a list of
# older free-form tags under each group (mapped via CAT_MAP); those came from real submissions and are not shipped.
CAT_GROUPS = {
    "marketplace / directory / listings": [],
    "quote / price comparison platform": [],
    "calculator / estimator tool": [],
    "guide / educational / reference content": [],
    "news / blog / publication": [],
    "resume & career tools": [],
    "communications / telephony software": [],
    "analytics / business intelligence software": [],
    "document / content management software": [],
    "finance / spend management software": [],
    "supply chain / inventory / order software": [],
    "industry management software (gym, school, studio)": [],
    "IT / security software": [],
    "training / learning software": [],
    "general / enterprise software & portals": [],
    "payment processing & hardware": [],
    "insurance / warranty / protection plans": [],
    "online store / retailer (general)": [],
    "furniture & bedding": [],
    "home goods & household": [],
    "jewellery & accessories": [],
    "pharmacy & health services": [],
    "scientific & lab instruments": [],
    "consumer gadgets & tools": [],
    "video games & entertainment": [],
    "repair / support / rental services": [],
    "professional / subscription / other services": [],
    "fitness programs & trackers": [],
    "food products": [],
    "loyalty / referral programs": [],
}
CATEGORIES = list(CAT_GROUPS) + ["other"]
CAT_MAP = {old: new for new, olds in CAT_GROUPS.items() for old in olds}
CAT_MAP.update({c: c for c in CATEGORIES})

BEST_TAGS = ["ease of use", "price/value", "product range/selection", "features/capabilities", "quality/materials", "accuracy/reliability",
             "design/aesthetics", "personalisation/customisation", "customer support/service", "delivery/shipping", "integrations/compatibility",
             "speed/performance", "trust/reputation/authenticity", "results/outcomes", "free offers/discounts", "other"]
WORST_TAGS = ["hard to use / learning curve", "high price", "limited features", "limited range/selection", "quality issues", "accuracy/reliability issues",
              "poor customer support", "delivery/shipping problems", "limited integrations/compatibility", "slow performance", "trust/reputation concerns",
              "free plan / trial limits", "other"]
AUDIENCES = ["consumers (general)", "homeowners/households", "gift buyers", "job seekers/students", "freelancers/solopreneurs", "small business",
             "mid-market/enterprise", "agencies", "developers", "specific profession"]
PRICE_MODELS = ["free", "freemium", "free trial then paid", "paid subscription", "usage-based / per-seat", "one-off purchase (fixed prices)",
                "price estimates/ranges only", "quote-based/custom", "commission/transaction fee", "not stated"]

PROFESSION_GROUPS = {
    "sales / customer support": ["sales", "support", "call center", "customer service", "recruit", "account manager", "representative"],
    "product / engineering": ["product", "engineer", "developer", "software", "analyst", "data", "designer", "graphic"],
    "research / science": ["research", "scientist", "chemist", "laborator", "investigator", "technician", "grain", "quality"],
    "trades / contractors": ["contractor", "plumber", "handyman", "electrician", "builder"],
    "healthcare": ["health", "dental", "prescriber", "pharmac", "medical", "clinic", "doctor", "nurse"],
    "finance / investing": ["invest", "accounts payable", "finance", "account"],
    "education": ["teacher", "educator", "tutor"],
    "operations / admin": ["operation", "clerk", "data entry", "transport", "logistic", "gym", "owner", "manager", "publisher"],
}


def prof_group(p: str) -> str:
    p = (p or "").lower()
    for g, kws in PROFESSION_GROUPS.items():
        if any(k in p for k in kws):
            return g
    return "other profession"


def audience_type(t: str) -> str:
    """Map a v5 or v6 audience tag to the v6 list."""
    t = (t or "").strip().lower()
    if t in AUDIENCES:
        return t
    return {"consumers": "consumers (general)"}.get(t, t if t in AUDIENCES else "consumers (general)")
