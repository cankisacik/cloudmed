"""
REST API routers, one module per resource:

    health.py        GET  /health
    auth.py          /api/v1/auth           register, login, me
    consultations.py /api/v1/consultations  CRUD of the caller's medical consultations
    knowledge.py     /api/v1/knowledge      knowledge base (public read, admin write)
    drugs.py         /api/v1/drugs          drug label lookup via openFDA
    users.py         /api/v1/users          account administration (admin)
"""
