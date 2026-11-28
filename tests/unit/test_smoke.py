def test_smoke_environment():
    import app
    assert app.__version__ == "0.1.0"
