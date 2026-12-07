from bucket.provider import AccessKey, Grant


def test_key_classification():
    temp = AccessKey("A", "bucket-cli-tmp-1234", [Grant("", "fullaccess")])
    marker = AccessKey("B", "bucket-cli-owner-mine", [])
    issued = AccessKey("C", "bucket-cli-mine-app", [Grant("mine", "readwrite")])
    foreign = AccessKey("D", "my-own-key", [Grant("mine", "read")])
    assert temp.is_internal() and not temp.is_tool_key()
    assert marker.is_owner_marker() and marker.is_internal() and not marker.is_tool_key()
    assert issued.is_tool_key() and not issued.is_internal()
    assert not foreign.is_tool_key() and not foreign.is_internal()


def test_key_with_grants_is_never_an_owner_marker():
    # A bucket named "owner-x" gets issued keys named "bucket-cli-owner-x-<label>": those carry
    # grants, so they must not be mistaken for markers.
    assert not AccessKey("E", "bucket-cli-owner-x-app", [Grant("owner-x", "readwrite")]).is_owner_marker()
