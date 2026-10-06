"""网页静态检查与独立来源 iframe 预览文档；不在控制面执行 JavaScript。"""
import html
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from domain.sandbox import SandboxDenied


class PreviewDocument(HTMLParser):
    def __init__(self, files):
        super().__init__(convert_charrefs=False)
        self.files = files
        self.output = []
        self.errors = []
        self.skip_script = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag in {'base', 'iframe', 'frame', 'frameset', 'object', 'embed', 'form'}:
            self.errors.append('受限预览不支持元素 ' + tag)
            return
        if tag == 'meta' and attributes.get('http-equiv', '').lower() not in {'', 'content-type'}:
            self.errors.append('受限预览不支持 HTTP 跳转或策略 meta')
            return
        for name, value in attrs:
            if name in {'src', 'href', 'action', 'formaction', 'poster', 'srcset', 'ping', 'background'} and value:
                if urlsplit(value).scheme or value.startswith('//'):
                    self.errors.append('请移除外部资源或跳转：' + value[:100])
                    return
        if tag == 'script' and attributes.get('src'):
            path = attributes['src'].removeprefix('./')
            if path not in self.files or PurePosixPath(path).suffix != '.js' or attributes.get('type') == 'module':
                self.errors.append('脚本必须是清单内普通 JS 文件：' + path)
            else:
                code = self.files[path].replace('</script', '<\\/script')
                self.output.append('<script>' + code + '</script>')
            self.skip_script = True
            return
        if tag == 'link' and attributes.get('rel') == 'stylesheet':
            path = attributes.get('href', '').removeprefix('./')
            if path not in self.files or PurePosixPath(path).suffix != '.css':
                self.errors.append('样式必须是清单内 CSS 文件：' + path)
            else:
                self.output.append('<style>' + self.files[path].replace('</style', '<\\/style') + '</style>')
            return
        if tag == 'a':
            attrs = [(k, v) for k, v in attrs if k not in {'href', 'target', 'ping', 'download'}]
        self.output.append('<' + tag + ''.join(' ' + k + ('="' + html.escape(v, quote=True) + '"' if v is not None else '')
                                              for k, v in attrs) + '>')

    def handle_endtag(self, tag):
        if tag == 'script' and self.skip_script:
            self.skip_script = False
            return
        self.output.append('</' + tag + '>')

    def handle_data(self, data):
        if not self.skip_script:
            self.output.append(data)

    def handle_entityref(self, name):
        self.output.append('&' + name + ';')

    def handle_charref(self, name):
        self.output.append('&#' + name + ';')


def check_web_project(files):
    parser = PreviewDocument(files)
    try:
        parser.feed(files.get('index.html', ''))
        parser.close()
    except Exception:
        parser.errors.append('HTML 结构无法解析')
    if not files.get('index.html', '').strip():
        parser.errors.append('缺少 index.html 内容')
    return {'profile': 'web-iframe-preview-v1', 'simulation': False, 'tests_passed': False,
            'preview_ready': not parser.errors, 'errors': parser.errors[:20],
            'manual_accepted': False, 'verification_scope': '静态资源检查；运行错误由浏览器报告，功能需人工验收',
            'isolation_scope': '浏览器独立来源、限制父页面访问；不是操作系统网络或资源隔离'}


def build_preview(files):
    check = check_web_project(files)
    if not check['preview_ready']:
        raise SandboxDenied('网页预览静态检查未通过：' + '; '.join(check['errors']))
    parser = PreviewDocument(files)
    parser.feed(files['index.html']); parser.close()
    # iframe 必须同时设置 sandbox=allow-scripts，绝不添加 allow-same-origin。
    policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
              "img-src data:; font-src 'none'; connect-src 'none'; media-src 'none'; "
              "frame-src 'none'; worker-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
    bootstrap = '''<script>(function(){
      const errors=[];
      function report(text){if(errors.length<10){errors.push(String(text).slice(0,1000));
        parent.postMessage({type:'xingshu-coding-preview',errors:errors.slice()},'*');}}
      addEventListener('error',e=>report(e.message+' @ '+e.lineno+':'+e.colno));
      addEventListener('unhandledrejection',e=>report(e.reason?.message||e.reason));
      addEventListener('DOMContentLoaded',()=>parent.postMessage({type:'xingshu-coding-preview',loaded:true,errors:errors.slice()},'*'));
    })();</script>'''
    return '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="' + policy + '">' + bootstrap + ''.join(parser.output)
