def coalesce(periods):
    periods.sort()
    output = []
    for start, end in periods:
        if output and start <= output[-1][1]:
            output[-1] = (output[-1][0], end)
        else:
            output.append((start, end))
    return output
