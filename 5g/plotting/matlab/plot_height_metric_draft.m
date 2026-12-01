%% 网络指标数据可视化
% 读取CSV文件并生成多种可视化图表

%% 设置中文字体支持
set(0,'defaultAxesFontName', 'SimHei');
set(0,'defaultTextFontName', 'SimHei');
set(groot, 'defaultAxesTickLabelInterpreter', 'none'); % 防止特殊字符被解释
%% 执行主函数
visualizeMetricsData();

function plotQosTrend(df, targetNames, targetColumns)
    % Plot QoS trend over time for multiple targets with normalized Y-axis
    % Input parameters:
    %   df: Table containing QoS data
    %   targetNames: Cell array of target names
    %   targetColumns: Column names or indices corresponding to target QoS data
    
    if nargin < 3
        error('Please provide target names and corresponding QoS data columns');
    end
    
    % Create figure with IEEE-compliant font settings
    figure('Position', [100, 100, 800, 500]);
    hold on;
    
    % Define line styles (solid, dashed, dash-dot, dotted, long dash, etc.)
    lineStyles = {'-', '--', '-.', ':', '- -'}; % 定义5种不同线型
    
    % Define x-axis values (speed points)
    x = [55, 70, 85,100, 115,130];
    
    % Determine the global min and max for normalization
    allData = [];
    for i = 1:length(targetNames)
        if isnumeric(targetColumns{i})
            y = df{1:min(end, length(x)), targetColumns{i}};
        else
            y = df{1:min(end, length(x)), targetColumns{i}};
        end
        allData = [allData; y];
    end
    
    % Compute global min and max
    globalMin = -2;
    globalMax = 7;
    
    % 获取颜色方案
    colors = lines(length(targetNames));
    
    % 绘制每个目标的归一化QoS趋势，使用不同线型
    for i = 1:length(targetNames)
        if isnumeric(targetColumns{i})
            y = df{1:min(end, length(x)), targetColumns{i}};
        else
            y = df{1:min(end, length(x)), targetColumns{i}};
        end
        
        % Normalize data to [0, 1]
        y_norm = (y - globalMin) / (globalMax - globalMin);
        
        % 循环选择线型，确保不同曲线有不同的线型
        lineStyleIdx = mod(i-1, length(lineStyles)) + 1;
        
        % 修正的绘图代码
        plot(x(1:length(y)), y_norm, 'o-', ...
            'Color', colors(i,:), ...
            'LineWidth', 1.5, ...
            'LineStyle', lineStyles{lineStyleIdx}, ...
            'MarkerSize', 6, ...
            'DisplayName', targetNames{i});
    end
    
    % Set chart properties with IEEE-compliant fonts

    xlabel('H(m)', 'FontName', 'Helvetica', 'FontSize', 11);
    ylabel('Normalized QoS', 'FontName', 'Helvetica', 'FontSize', 11);
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3);
    
    % Set x-axis ticks and limits
    set(gca, 'XTick', x);
    xlim([min(x), max(x)]);
    ylim([0, 1]);  % Ensure Y-axis spans from 0 to 1
    
    % Set font for axis tick labels
    set(gca, 'FontName', 'Helvetica', 'FontSize', 8);
    
    % Add legend with IEEE-compliant font
    legend('Location', 'best', 'FontName', 'Helvetica', 'FontSize', 8);
    
    % Save image with high resolution
    print(generatedOutputPath('qos_trend_multi_target_normalized.png'), '-dpng', '-r300');
end
%% 读取数据函数
function df = readMetricsData(filePath)
    try
        df = readtable(filePath);
        fprintf('成功读取数据，共%d行，%d列\n', height(df), width(df));
    catch
        fprintf('错误：未找到%s文件\n', filePath);
        % 生成模拟数据
        df = generateSampleData();
    end
end

%% 生成模拟数据函数
function df = generateSampleData(nSamples)
    if nargin < 1
        nSamples = 50;
    end
    
    % 设置随机种子以确保结果可复现
    rng(42);
    
    % 生成QoS数据（随时间递减的趋势+随机波动）
    qos = 10 - linspace(0, 9, nSamples)' * 0.1 + randn(nSamples, 1) * 0.5;
    
    % 生成切换率（略微递增）
    handoverRate = 0.129 + linspace(0, nSamples-1, nSamples)' * 0.00005 + randn(nSamples, 1) * 0.0005;
    
    % 生成比特率（略微递增的大数值）
    bitrate = 522997247638.3711 + linspace(0, nSamples-1, nSamples)' * 100000 + randn(nSamples, 1) * 50000;
    
    % 生成失败率（保持为0）
    failure = zeros(nSamples, 1);
    
    % 生成U_B, U_C, U_D（U_B较大，U_C为负值，U_D较小）
    uB = 24443.63 * ones(nSamples, 1) + randn(nSamples, 1) * 0.1;
    uC = -4870.0 * ones(nSamples, 1) + randn(nSamples, 1) * 0.1;
    uD = 225.39 * ones(nSamples, 1) + randn(nSamples, 1) * 0.01;
    
    % 创建表格
    df = table(qos, handoverRate, bitrate, failure, uB, uC, uD, ...
        'VariableNames', {'QOS', 'handover_rate', 'bitrate', 'failure', 'U_B', 'U_C', 'U_D'});
    
    % 保存为CSV文件（可选）
    writetable(df, generatedOutputPath('metrics_data.csv'));
    fprintf('已生成%d条模拟数据并保存到独立输出目录中的metrics_data.csv\n', nSamples);
end


%% 绘制切换率与失败率关系散点图
function plotHandoverVsFailure(df)
    figure('Position', [100, 100, 800, 500]);
    scatter(df.handover_rate, df.failure, 30, [0 0.5 0], 'filled', 'MarkerFaceAlpha', 0.5);
    title('切换率与失败率关系');
    xlabel('切换率');
    ylabel('失败率');
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3);
    
    % 保存图像
    print(generatedOutputPath('handover_vs_failure.png'), '-dpng', '-r300');
end

%% 绘制各指标箱线图
function plotBoxplot(df)
    figure('Position', [100, 100, 1000, 600]);
    
    % 排除bitrate列（数值太大，影响其他指标显示）
    data = table2array(df(:, {'QOS', 'handover_rate', 'failure', 'U_B', 'U_C', 'U_D'}));
    boxplot(data, 'Labels', {'QOS', '切换率', '失败率', 'U_B', 'U_C', 'U_D'});
    title('各指标分布箱线图');
    ylabel('值');
    set(gca, 'XTickLabelRotation', 45);
    
    % 保存图像
    print(generatedOutputPath('metrics_boxplot.png'), '-dpng', '-r300');
end

%% 绘制相关系数热图
function plotCorrelationHeatmap(df)
    figure('Position', [100, 100, 800, 700]);
    
    % 计算相关系数矩阵
    corrMatrix = corr(table2array(df(:, {'QOS', 'handover_rate', 'bitrate', 'failure', 'U_B', 'U_C', 'U_D'})));
    
    % 创建热图
    h = heatmap(corrMatrix, 'Colormap', jet, 'FontSize', 10);
    h.Title = '各指标相关系数热图';
    h.XLabel = '指标';
    h.YLabel = '指标';
    h.XDisplayLabels = {'QOS', '切换率', '比特率', '失败率', 'U_B', 'U_C', 'U_D'};
    h.YDisplayLabels = {'QOS', '切换率', '比特率', '失败率', 'U_B', 'U_C', 'U_D'};
    
    % 设置颜色条格式
    colorbar;
    caxis([-1 1]);
    
    % 保存图像
    print(generatedOutputPath('correlation_heatmap.png'), '-dpng', '-r300');
end

%% 绘制U_B、U_C、U_D对比图
function plotUtilityComparison(df)
    figure('Position', [100, 100, 1000, 600]);
    
    % 绘制柱状图
    x = 1:height(df);
    barWidth = 0.25;
    bar(x - barWidth, df.U_B, barWidth, 'FaceColor', [0.2 0.6 0.8], 'EdgeColor', 'none');
    hold on;
    bar(x, df.U_C, barWidth, 'FaceColor', [0.9 0.6 0.1], 'EdgeColor', 'none');
    bar(x + barWidth, df.U_D, barWidth, 'FaceColor', [0.2 0.7 0.2], 'EdgeColor', 'none');
    
    % 设置图表属性
    title('U_B、U_C、U_D对比');
    xlabel('样本');
    ylabel('效用值');
    legend('U_B', 'U_C', 'U_D', 'Location', 'best');
    set(gca, 'XTick', x, 'XTickLabel', arrayfun(@(x) sprintf('S%d', x), x, 'UniformOutput', false));
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3);
    xlim([0.5, length(x) + 0.5]);
    hold off;
    
    % 保存图像
    print(generatedOutputPath('utility_comparison.png'), '-dpng', '-r300');
end
%% 主函数
function visualizeMetricsData(filePath)
    if nargin < 1
        filePath = projectInputPath('metrics_datahrss.csv');
    end
    
    % 读取数据
    df = readMetricsData(filePath);
    
    % 显示数据基本信息
    disp('数据基本信息：');
    summary(df);
    targetNames = {'RSS', 'RSS-H','DQN'};
    targetColumns = {'bitrate', 'bitrate2','bitrate3'};
    % 绘制各种图表
    plotQosTrend(df,targetNames,targetColumns);
    %plotHandoverVsFailure(df);
    %plotBoxplot(df);
    %plotCorrelationHeatmap(df);
    %plotUtilityComparison(df);
end

%% Paths added during directory organization (2026-10-21)
function path = projectInputPath(fileName)
    projectRoot = fileparts(fileparts(fileparts(mfilename('fullpath'))));
    path = fullfile(projectRoot, 'experiments', 'historical', 'tables', fileName);
end

function path = generatedOutputPath(fileName)
    [scriptDir, scriptName] = fileparts(mfilename('fullpath'));
    projectRoot = fileparts(fileparts(scriptDir));
    outputDir = fullfile(projectRoot, 'experiments', 'new_runs', 'plots', 'matlab', scriptName);
    if ~exist(outputDir, 'dir')
        mkdir(outputDir);
    end
    path = fullfile(outputDir, fileName);
end
