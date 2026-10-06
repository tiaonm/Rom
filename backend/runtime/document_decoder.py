"""受控文档解码子程序：只接收字节，不接受路径，不提取附件或执行宏。"""
import base64
import io
import json
import sys
import zipfile
import xml.etree.ElementTree as ET


def decode(suffix, raw):
    if suffix == '.docx':
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if len(archive.infolist()) > 200:
                raise ValueError('DOCX_ENTRY_LIMIT')
            info = archive.getinfo('word/document.xml')
            if info.file_size > 1024 * 1024 or info.flag_bits & 1:
                raise ValueError('DOCX_XML_LIMIT')
            data = archive.read(info)
            if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
                raise ValueError('XML_ENTITY_DENIED')
            root = ET.fromstring(data)
            ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
            text = '\n'.join(''.join(p.itertext()) for p in root.iter(ns + 'p'))
    elif suffix == '.pdf':
        import pypdf
        # 解码配置仅影响该短命子进程，不修改后端或其他任务的全局状态。
        pypdf.apply_configuration(pypdf.Configuration(
            maximum_declared_stream_length=1024 * 1024, zlib_maximum_output_length=1024 * 1024,
            lzw_maximum_output_length=1024 * 1024, run_length_maximum_output_length=1024 * 1024,
            array_based_stream_maximum_output_length=1024 * 1024,
            page_tree_maximum_entries=100, page_tree_maximum_depth=20,
            xform_maximum_invocations_per_extraction=50))
        reader = pypdf.PdfReader(io.BytesIO(raw), strict=True, root_object_recovery_limit=100)
        if reader.is_encrypted or len(reader.pages) > 20:
            raise ValueError('PDF_ENCRYPTED_OR_PAGE_LIMIT')
        pages = [page.extract_text() or '' for page in reader.pages]
        text = '\n'.join(f'[第 {i + 1} 页]\n{page}' for i, page in enumerate(pages))
        if not any(page.strip() for page in pages):
            raise ValueError('PDF_NO_TEXT_REQUIRES_OCR')
    else:
        raise ValueError('FORMAT_UNSUPPORTED')
    if len(text) > 24000:
        raise ValueError('DOCUMENT_TEXT_LIMIT')
    return text


if __name__ == '__main__':
    try:
        request = json.loads(sys.stdin.buffer.read(750000))
        result = {'text': decode(request['suffix'], base64.b64decode(request['data'], validate=True))}
    except Exception as exc:
        # 不泄漏库错误中的用户正文；错误码仅用于标记“未读取”。
        result = {'error': str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else 'DOCUMENT_PARSE_FAILED'}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=True).encode('ascii'))
