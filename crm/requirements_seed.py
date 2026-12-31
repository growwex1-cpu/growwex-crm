"""
Initial requirement catalogue, taken from the Kota Broker "Our Services" flyer (www.kotabroker.com).
PURE DATA (no imports) so migration 0029 and the tests can both use it. After the migration runs, the database is
the source of truth: an authorised admin edits everything in Settings > Requirements and this file is never read again.

Format
  CATEGORIES: key -> dict(name, name_hi, sheet_tab, sort)
  REQUIREMENTS: category key -> [(name, name_hi, aliases, amount_required, amount_hint, calling_required)]
  FIELDS: category key -> [ (requirement name or None, key, label, type, required, options(list), help) ]
          requirement None = asked for every requirement of the category.

Where the flyer lists the same service under two headings (Licensing & Certification, Marketing & Business
Promotion appear under both Industrial and Business Planning) the names are prefixed "Industrial:" / "Business:"
so each stays selectable and searchable on its own.
"""

CATEGORIES = [
    ("loans", "Loans", "सभी तरह के लोन", "Loans"),
    ("insurance", "Insurance", "सभी तरह के बीमा", "Insurance"),
    ("property", "Property", "प्रॉपर्टी संबंधित कार्य", "Property"),
    ("investments", "Investments", "निवेश", "Investments"),
    ("credit_cards", "Credit Cards", "क्रेडिट कार्ड", "Credit Cards"),
    ("industrial_business", "Industrial / Business Planning", "औद्योगिक एवं बिज़नेस प्लानिंग", "Industrial & Business Planning"),
]

# (name, name_hi, aliases, amount_required, amount_hint, calling_required)
REQUIREMENTS = {
    "loans": [
        ("Business/MSME Loan", "बिज़नेस / MSME लोन", "business loan, msme, sme, working capital", True, "Loan amount needed", True),
        ("Home Loan", "होम लोन", "housing loan, home purchase, construction loan", True, "Loan amount needed", True),
        ("Personal Loan", "पर्सनल लोन", "pl, salary loan, instant loan", True, "Loan amount needed", True),
        ("Car/Vehicle Loan", "कार / व्हीकल लोन", "car loan, auto loan, vehicle finance, two wheeler, bike loan", True, "Loan amount needed", True),
        ("Mortgage Loan / Loan Against Property", "मॉर्गेज लोन / लोन अगेंस्ट प्रॉपर्टी", "lap, mortgage, property loan", True, "Loan amount needed", True),
        ("CC/OD Limit", "सीसी / ओडी लिमिट", "cash credit, overdraft, cc limit, od limit", True, "Limit needed", True),
    ],
    "insurance": [
        ("Life Insurance", "जीवन बीमा", "term plan, term insurance, endowment, ulip, lic", True, "Sum assured / cover", True),
        ("Health Insurance", "स्वास्थ्य बीमा", "mediclaim, family floater, medical insurance", True, "Cover amount", True),
        ("Accidental Insurance", "दुर्घटना बीमा", "personal accident, pa cover", True, "Cover amount", True),
        ("General Insurance", "सामान्य बीमा", "fire, marine, travel, home insurance", True, "Cover amount", True),
        ("Motor Insurance", "मोटर बीमा", "car insurance, bike insurance, vehicle insurance, two wheeler insurance", True, "Insured value (IDV) / premium", True),
        ("Non-motor Insurance", "नॉन-मोटर बीमा", "fire, shop insurance, property insurance, liability", True, "Cover amount", True),
    ],
    "property": [
        ("Property Buy / Sell", "प्रॉपर्टी खरीद / बिक्री", "buy property, sell property, plot, flat, house, shop", True, "Budget / expected price", False),
        ("Land Use Change", "लैंड यूज़ चेंज", "luc, conversion, 90a, residential, commercial, industrial", False, "Estimated fee / budget (optional)", False),
        ("Property Registry", "संपत्ति रजिस्ट्री", "registry, sale deed, registration", False, "Property value (optional)", False),
        ("Mutation (Namantaran)", "नामांतरण", "mutation, namantaran, name transfer", False, "", False),
        ("Building Plan Approval", "बिल्डिंग प्लान अप्रूवल", "building plan, map approval, naksha", False, "", False),
        ("Document Attestation / Notary / Affidavit", "दस्तावेज सत्यापन, नोटरी, अफिडेविट", "notary, affidavit, attestation", False, "", False),
        ("Registrar Work", "रजिस्ट्रार वर्क", "registrar, sub registrar, deed", False, "", False),
        ("Sale Permission", "सेल परमिशन", "sale permission, sale noc", False, "", False),
        ("Map Pass (Naksha Pass)", "नक्शा पास करवाना", "naksha pass, map pass, site plan", False, "", False),
    ],
    "investments": [
        ("Mutual Funds", "म्यूचुअल फंड", "mf, sip, lumpsum, elss", True, "Investment amount", True),
        ("Financial Planning", "फाइनेंशियल प्लानिंग", "wealth, goal planning, portfolio", False, "Investable amount (optional)", False),
        ("Property / Flats (Investment)", "प्रॉपर्टी / फ्लैट्स", "flat, real estate investment, plot investment", True, "Budget", False),
        ("Retirement Planning", "रिटायरमेंट प्लानिंग", "pension, retirement, nps", False, "Corpus / monthly amount (optional)", False),
        ("Fixed Deposit (FD)", "फिक्स्ड डिपॉज़िट", "fd, term deposit", True, "Deposit amount", True),
        ("NPS", "एनपीएस", "national pension scheme, pension", True, "Contribution amount", False),
    ],
    "credit_cards": [
        ("HDFC Bank Credit Card", "एचडीएफसी बैंक क्रेडिट कार्ड", "hdfc, hdfc card", False, "Limit wanted (optional)", True),
        ("SBI Credit Card", "एसबीआई क्रेडिट कार्ड", "sbi, sbi card", False, "Limit wanted (optional)", True),
        ("Axis Bank Credit Card", "एक्सिस बैंक क्रेडिट कार्ड", "axis, axis card", False, "Limit wanted (optional)", True),
        ("IndusInd Bank Credit Card", "इंडसइंड बैंक क्रेडिट कार्ड", "indusind, indusind card", False, "Limit wanted (optional)", True),
        ("Other Bank Credit Card", "अन्य बैंक क्रेडिट कार्ड", "other bank, icici, kotak, yes bank, rbl, idfc, bob", False, "Limit wanted (optional)", True),
    ],
    "industrial_business": [
        ("Industrial: Land Acquisition", "भूमि अधिग्रहण", "industrial land, plot allotment, riico", False, "Budget (optional)", False),
        ("Industrial: Construction & Setup", "औद्योगिक निर्माण और सेटअप", "factory setup, plant setup, industrial construction", False, "Project cost (optional)", False),
        ("Industrial: Project Funding & Loan", "प्रोजेक्ट फंडिंग और लोन", "project finance, term loan, funding", True, "Funding needed", True),
        ("Industrial: Marketing & Business Promotion", "मार्केटिंग और बिज़नेस प्रमोशन", "marketing, promotion, branding", False, "Budget (optional)", False),
        ("Industrial: Licensing & Certification", "लाइसेंसिंग और सर्टिफिकेशन", "license, licence, certification, iso, factory licence", False, "", False),
        ("Industrial: Government Subsidy Scheme", "सरकारी सब्सिडी योजना", "subsidy, government scheme, pmegp, riico subsidy", False, "Project cost (optional)", False),
        ("Business: Mudra Loan / Startup Loan", "मुद्रा लोन या स्टार्टअप लोन", "mudra, pmmy, startup, shishu, kishor, tarun", True, "Loan amount needed", True),
        ("Business: Licensing & Certification", "लाइसेंसिंग और सर्टिफिकेशन", "license, licence, certification, fssai, trade licence", False, "", False),
        ("Business: Finance / Loan", "फाइनेंस / लोन", "business finance, business loan", True, "Loan amount needed", True),
        ("Business: Marketing & Business Promotion (Online / Offline)", "मार्केटिंग और बिज़नेस प्रमोशन (ऑनलाइन / ऑफलाइन)", "online marketing, offline marketing, digital marketing, seo, ads", False, "Budget (optional)", False),
        ("Business: GST Registration", "जीएसटी रजिस्ट्रेशन", "gst, gstin, gst registration", False, "", False),
        ("Business: Udyam / Sanstha Aadhaar Registration", "उद्यम / संस्था आधार रजिस्ट्रेशन", "udyam, udyog aadhaar, msme registration, sanstha aadhaar", False, "", False),
    ],
}

YN = ["Yes", "No"]
FIELDS = {
    "loans": [
        (None, "loan_tenure_years", "Preferred Tenure (years)", "number", False, [], ""),
        (None, "existing_emi", "Existing EMIs (Rs per month)", "amount", False, [], "Total of all current loan EMIs."),
        (None, "cibil_score", "CIBIL Score", "number", False, [], "If the customer knows it."),
        ("Business/MSME Loan", "business_turnover", "Annual Turnover", "amount", False, [], ""),
        ("Business/MSME Loan", "business_vintage_years", "Business Vintage (years)", "number", False, [], ""),
        ("Business/MSME Loan", "business_type", "Business Type", "select", False,
         ["Proprietorship", "Partnership", "Private Limited", "LLP", "Other"], ""),
        ("Home Loan", "property_value", "Property Value", "amount", False, [], ""),
        ("Home Loan", "home_loan_purpose", "Purpose", "select", False,
         ["Purchase", "Construction", "Plot + Construction", "Renovation", "Balance Transfer"], ""),
        ("Mortgage Loan / Loan Against Property", "property_value", "Property Value", "amount", False, [], ""),
        ("Mortgage Loan / Loan Against Property", "property_type", "Property Type", "select", False,
         ["Residential", "Commercial", "Industrial", "Plot / Land"], ""),
        ("Car/Vehicle Loan", "vehicle_make_model", "Vehicle Make & Model", "text", False, [], ""),
        ("Car/Vehicle Loan", "vehicle_condition", "New or Used", "select", False, ["New", "Used"], ""),
        ("CC/OD Limit", "limit_type", "Limit Type", "select", False, ["Cash Credit (CC)", "Overdraft (OD)"], ""),
    ],
    "insurance": [
        (None, "customer_age", "Age of Insured", "number", False, [], ""),
        (None, "existing_policy", "Has an existing policy?", "yesno", False, [], ""),
        ("Life Insurance", "life_plan_type", "Plan Type", "select", False,
         ["Term", "Endowment", "ULIP", "Whole Life", "Child Plan", "Pension / Annuity"], ""),
        ("Health Insurance", "members_to_cover", "Members to Cover", "number", False, [], ""),
        ("Health Insurance", "pre_existing_disease", "Pre-existing disease?", "yesno", False, [], ""),
        ("Motor Insurance", "vehicle_number", "Vehicle Number", "text", False, [], ""),
        ("Motor Insurance", "vehicle_type", "Vehicle Type", "select", False, ["Car", "Two Wheeler", "Commercial Vehicle", "Other"], ""),
        ("Motor Insurance", "policy_expiry_date", "Current Policy Expiry", "date", False, [], "DD/MM/YYYY"),
        ("General Insurance", "risk_to_insure", "What is to be insured?", "text", False, [], ""),
        ("Non-motor Insurance", "risk_to_insure", "What is to be insured?", "text", False, [], ""),
    ],
    "property": [
        (None, "property_type", "Property Type", "select", False,
         ["Residential", "Commercial", "Industrial", "Agricultural", "Plot / Land"], ""),
        (None, "property_location", "Property Location / Address", "textarea", False, [], ""),
        (None, "plot_khasra_no", "Plot / Khasra No.", "text", False, [], ""),
        (None, "property_area", "Area (sq ft / sq yd / bigha)", "text", False, [], ""),
        ("Property Buy / Sell", "buy_or_sell", "Buy or Sell?", "select", True, ["Buy", "Sell"], ""),
        ("Land Use Change", "current_use", "Current Land Use", "text", False, [], ""),
        ("Land Use Change", "required_use", "Required Land Use", "select", False, ["Residential", "Commercial", "Industrial", "Institutional"], ""),
        ("Property Registry", "party_names", "Buyer / Seller Names", "text", False, [], ""),
        ("Mutation (Namantaran)", "mutation_reason", "Reason for Mutation", "select", False,
         ["Sale", "Inheritance", "Gift", "Partition", "Other"], ""),
    ],
    "investments": [
        (None, "risk_profile", "Risk Profile", "select", False, ["Low", "Moderate", "High"], ""),
        (None, "investment_horizon_years", "Investment Horizon (years)", "number", False, [], ""),
        ("Mutual Funds", "mf_mode", "SIP or Lumpsum", "select", False, ["SIP", "Lumpsum", "Both"], ""),
        ("Mutual Funds", "monthly_sip_amount", "Monthly SIP Amount", "amount", False, [], ""),
        ("Retirement Planning", "retirement_age", "Planned Retirement Age", "number", False, [], ""),
        ("Property / Flats (Investment)", "preferred_location", "Preferred Location", "text", False, [], ""),
    ],
    "credit_cards": [
        (None, "existing_credit_card", "Has an existing credit card?", "yesno", False, [], ""),
        (None, "card_preference", "Card Preference", "select", False,
         ["Lifestyle", "Travel", "Cashback", "Fuel", "Shopping", "Premium", "No preference"], ""),
        (None, "pan_available", "PAN available?", "yesno", False, [], ""),
    ],
    "industrial_business": [
        (None, "business_name", "Business / Firm Name", "text", False, [], ""),
        (None, "business_type", "Business Type", "select", False,
         ["Proprietorship", "Partnership", "Private Limited", "LLP", "Society / Trust", "Other"], ""),
        (None, "business_location", "Business Location", "text", False, [], ""),
        ("Business: GST Registration", "annual_turnover", "Expected Annual Turnover", "amount", False, [], ""),
        ("Business: Udyam / Sanstha Aadhaar Registration", "pan_available", "PAN available?", "yesno", False, [], ""),
        ("Industrial: Government Subsidy Scheme", "scheme_name", "Scheme Name", "text", False, [], ""),
        ("Industrial: Land Acquisition", "land_area", "Land Area Required", "text", False, [], ""),
        ("Industrial: Construction & Setup", "project_cost", "Estimated Project Cost", "amount", False, [], ""),
        ("Industrial: Project Funding & Loan", "project_cost", "Estimated Project Cost", "amount", False, [], ""),
    ],
}
