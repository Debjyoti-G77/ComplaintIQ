# Third-party notices

## Consumer Complaint Pipeline

- Upstream repository — https://github.com/MarkPhamm/consumer_complaint_pipeline
- Inspected commit — `cda7c2dce43f2c201c6d415c091c1d6abbda05eb`
- Source file — `include/cfpb_api_client.py`
- Adapted file — `complaintiq/cfpb.py`
- License — Apache License, Version 2.0. [The repository's LICENSE](LICENSE) is an exact copy of the upstream license file. The inspected commit had no separate upstream NOTICE file or copyright header in the adapted source file.

ComplaintIQ modified the client to use Python's standard-library HTTP transport. It retains the API endpoint, JSON request headers, date parameter mapping, and the upstream approach of bounded GET retries with exponential backoff. ComplaintIQ rewrote pagination and response validation, added server-directed retry handling, and removed the original company helpers and offset-only fallback.

The [CFPB search API specification](https://github.com/cfpb/ccdb5-api/blob/main/swagger-config.yaml) and [server pagination implementation](https://github.com/cfpb/ccdb5-api/blob/9bf8c3e8b013d846394dd285bb49470a23ead628/complaint_search/es_interface.py#L54) were consulted as references.
