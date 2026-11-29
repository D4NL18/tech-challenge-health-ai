from finetuning.preprocessing import curation


def test_public_load_config():
    assert "dedup" in curation.load_config()
