import { createRoot } from 'react-dom/client';
import { LocalHistory } from '../src/pages/market/LocalHistory';
import { readHistoryFile } from '../src/pages/market/localPrices';

const root = document.getElementById('root')!;
async function openPack() {
  const pack = document.getElementById('pack') as HTMLTemplateElement;
  const raw = atob(pack.content.textContent ?? '');
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  const book = await readHistoryFile(new File([bytes], pack.dataset.sha + '.json.gz'));
  pack.remove();
  createRoot(root).render(<LocalHistory initialBook={book} />);
}
void openPack().catch(() => {
  root.textContent = '无法核对价格文件。请用新版 Edge 或 Chrome 打开本页的完整副本。';
});
