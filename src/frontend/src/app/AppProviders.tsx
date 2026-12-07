import { useLayoutEffect, type ReactNode } from 'react';
import { listenForSessionChanges } from './queryClient';
import { App as AntApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { appTheme } from '../theme';

export function AppProviders({ client, children }: { client: QueryClient; children: ReactNode }) {
  useLayoutEffect(() => listenForSessionChanges(client), [client]);
  return (
    <QueryClientProvider client={client}>
      <ConfigProvider theme={appTheme} locale={zhCN}>
        <AntApp>{children}</AntApp>
      </ConfigProvider>
    </QueryClientProvider>
  );
}
