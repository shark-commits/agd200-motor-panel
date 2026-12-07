"""Download interface remains locked until a verified hardware procedure exists."""
class UPLDownloadService:
    def download(self, binary_path):
        raise RuntimeError('下载未开放：安全停车与下载流程尚未完成现场验证')

    def wait_for_completion(self):
        raise RuntimeError('没有已启动的下载任务')

    def get_download_status(self):
        return {'state': 'locked', 'reason': '安全停车与下载流程尚未完成现场验证'}
