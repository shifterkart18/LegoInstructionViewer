from lego_viewer.metadata_images import ALLOWED_HOSTS


def test_catalog_image_hosts_are_explicitly_allowed() -> None:
    assert "cdn.rebrickable.com" in ALLOWED_HOSTS
    assert "images.brickset.com" in ALLOWED_HOSTS
    assert "www.lego.com" in ALLOWED_HOSTS
