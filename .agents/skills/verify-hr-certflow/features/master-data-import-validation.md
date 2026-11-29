# Master-data import validation

HR bulk-imports employees and certificate types from CSV. Before any row is written the API validates the file and reports row-level reasons in Chinese. An all-invalid file is rejected without touching the database; that is the part driven here.

## Sub-features

- `employee-template`, `certificate-type-template` — downloadable UTF-8 (BOM) CSV templates.
- `empty-file-rejected` — empty upload → 400 `CSV 文件不能为空`.
- `invalid-employee-rows` — missing name, unknown status, invalid email, missing number.
- `invalid-certificate-type-rows` — missing code, non-integer validity months.
- `create-employee-validation` — payload `{"employee_no": ""}` → 422 naming `employee_no` and `name`.

## How to get to it (user POV)

- 人员管理 page → 下载导入模板 / 导入; 证书类型 page → 下载导入模板.
- API: `GET …/import-template.csv`, `POST …/import.csv` under `/api/v1/employees` and `/api/v1/certificate-types`.

## Driving it with verify.py

Preconditions:

- `verify.py doctor` passes; fixtures are the synthetic rows in `scripts/verify.py` (`V001`, `合成员工乙`, `CT-SYN-01`), every row invalid on purpose.

- **Run.** `verify.py drive master-data-import-validation`.
- **Templates.** Both template steps → 200 attachments starting with the BOM and the header row.
- **Empty file.** `empty-file-rejected` → 400 `{"detail":"CSV 文件不能为空"}`.
- **Invalid rows.** `invalid-employee-rows` → 200 `failed:4, created:0, updated:0` with four messages; `invalid-certificate-type-rows` → `failed:2`.
- **Validation.** `create-employee-validation` → 422 whose `detail[].loc` names `employee_no` and `name`.

## Gotchas

- One valid row makes the import query the database (500 against the sentinel). Keep fixtures all-invalid.
- The duplicate-employee-number check needs a valid first row, so it is not covered here (`backend/tests/test_data_operations.py`).
- Messages are Chinese by product rule: assert on them literally.
